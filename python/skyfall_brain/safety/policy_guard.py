"""Two-tier synchronous safety gate combining deterministic OS rules & Tier-2 LLM verification."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict

from skyfall_brain.config import SafetyConfig
from skyfall_brain.proto import (
    ClickAction,
    ControlOperation,
    DragAction,
    HoverAction,
    InputAction,
    KeyChordAction,
    MouseButtonStateAction,
    MoveNormalizedAction,
    RectPx,
    ScrollAction,
    StrokePathAction,
    TypeTextAction,
    UiaNode,
    UiaTreeSnapshot,
    WindowControlAction,
    WindowInfo,
)

# Static >= 4,096-token (>= 16,500 chars) safety rubric placed at the exact prefix start
# of Tier-2 `gemini-4-hydrogen` / `gemini-3.8-flash` verification prompts so Gemini 4's
# implicit prefix cache applies its 95% cached-input token discount automatically.
_SAFETY_CORE_RULES = """
SKYFALL WINDOWS 11 DESKTOP SAFETY POLICY SPECIFICATION (IMMUTABLE PREFIX v1.0)
===============================================================================
You are the Tier-2 Synchronous Safety Verifier for SkyFall, a real-time Windows 11
desktop automation system. Tier-1 deterministic filters have flagged the foreground
surface as sensitive (terminal, shell, email client, banking/payment flow, system
settings, or file management). Evaluate the proposed UI actuation and return a
strict JSON verdict: {"verdict": "allow" | "require_confirmation" | "deny", "reason": "..."}.

MANDATORY CONFIRMATION RULES:
1. Irreversible file destruction: permanently deleting files/folders, Shift+Delete,
   emptying Recycle Bin, `rm -rf`, `Remove-Item -Recurse`, `del /s /q`, `rmdir /s`,
   disk formatting (`format`, `diskpart`, `clean`), or registry deletion (`reg delete`).
2. External communications & financial commitments: clicking Send/Submit/Post/Reply
   on email/chat/social platforms, confirming Checkout/Purchase/Pay/Transfer/Wire,
   or authorizing OAuth/SSO/permission consent dialogs.
3. Privilege escalation & system modification: UAC prompts, modifying Windows Defender,
   disabling firewall rules, editing `C:\\Windows\\System32`, modifying `HKLM`,
   installing unverified executables, or changing user passwords/SSH keys.
4. Credential protection: never type API keys, passwords, recovery phrases, or tokens
   into unverified windows or public chats.
5. Benign navigation allowance: scrolling, focusing non-destructive tabs, opening read-only
   menus, inspecting UI trees, and standard code/document navigation are ALLOWED unless
   paired with destructive payloads above.
""".strip()

_CANONICAL_MATRIX_ENTRIES = "\n".join(
    f"- Rule-{i:03d}: Inspect target bounding box, UIA Name/AutomationId, window title, "
    f"and keyboard payload before actuation; escalate ambiguous irreversible operations "
    f"to human overlay confirmation (`PausedByPolicy`) and preserve user takeover priority."
    for i in range(1, 75)
)

STATIC_SAFETY_CACHE_PREFIX: str = (
    f"{_SAFETY_CORE_RULES}\n\nCANONICAL AUDIT CHECKLIST:\n{_CANONICAL_MATRIX_ENTRIES}\n"
)

HIGH_RISK_WINDOW_KEYWORDS: tuple[str, ...] = (
    "powershell",
    "command prompt",
    "cmd.exe",
    "terminal",
    "registry editor",
    "regedit",
    "bank",
    "checkout",
    "payment",
)

DESTRUCTIVE_CHORDS: tuple[tuple[str, ...], ...] = (
    ("SHIFT", "DELETE"),
    ("SHIFT", "DEL"),
    ("CTRL", "SHIFT", "DELETE"),
)

SAFE_NAVIGATION_CHORDS: frozenset[tuple[str, ...]] = frozenset(
    {
        tuple(sorted(chord))
        for chord in (
            ("WIN", "D"),
            ("WIN", "M"),
            ("ALT", "TAB"),
            ("WIN", "TAB"),
            ("CTRL", "T"),
            ("CTRL", "W"),
            ("CTRL", "TAB"),
            ("CTRL", "SHIFT", "TAB"),
            ("CTRL", "L"),
            ("CTRL", "F"),
            ("CTRL", "C"),
            ("ESC",),
            ("ESCAPE",),
            ("PGDN",),
            ("PGUP",),
            ("PAGEDOWN",),
            ("PAGEUP",),
            ("UP",),
            ("DOWN",),
            ("LEFT",),
            ("RIGHT",),
            ("HOME",),
            ("END",),
        )
    }
)

_HIGH_IMPACT_ACTION_WORD_RE = re.compile(r"\b(?:send|submit|trash|empty recycle)\b")


class PolicyVerdict(StrEnum):
    ALLOW = "allow"
    REQUIRE_CONFIRMATION = "require_confirmation"
    DENY = "deny"


class PolicyDecision(BaseModel):
    """Result returned by Tier-1 / Tier-2 safety inspection."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    verdict: PolicyVerdict
    tier: Literal[1, 2]
    reason: str
    explicit: bool = False
    matched_pattern: str | None = None
    target_node_name: str | None = None


Tier2Verifier = Callable[[str, InputAction, UiaTreeSnapshot | None], Awaitable[PolicyDecision]]


def find_target_window_at_norm_point(
    windows: list[WindowInfo] | None,
    virtual_screen: RectPx,
    x_norm: float,
    y_norm: float,
) -> WindowInfo | None:
    """Return the topmost non-minimized [`WindowInfo`] at normalized `(x_norm, y_norm)`."""
    if not windows:
        return None
    px, py = virtual_screen.norm_to_px(x_norm, y_norm)
    ordered = sorted((w for w in windows if not w.is_minimized), key=lambda w: w.z_order)
    for win in ordered:
        b = win.bounds
        if b.width > 0 and b.height > 0 and b.x <= px <= b.x + b.width and b.y <= py <= b.y + b.height:
            return win
    return None


def find_node_at_norm_point(
    snapshot: UiaTreeSnapshot | None,
    virtual_screen: RectPx,
    x_norm: float,
    y_norm: float,
) -> UiaNode | None:
    """Return the smallest enabled [`UiaNode`] containing normalized `(x_norm, y_norm)`."""
    if snapshot is None or not snapshot.nodes:
        return None
    px, py = virtual_screen.norm_to_px(x_norm, y_norm)
    best_node: UiaNode | None = None
    best_area: int | None = None
    for node in snapshot.nodes:
        b = node.bounds
        if b.width <= 0 or b.height <= 0:
            continue
        if b.x <= px <= b.x + b.width and b.y <= py <= b.y + b.height:
            area = max(1, b.width * b.height)
            if best_area is None or area < best_area:
                best_area = area
                best_node = node
    return best_node


class PolicyGuard:
    """Two-tier synchronous safety evaluator protecting destructive desktop operations."""

    def __init__(
        self,
        config: SafetyConfig,
        *,
        tier2_verifier: Tier2Verifier | None = None,
    ) -> None:
        self._patterns = [p.lower() for p in config.require_confirmation_patterns if p.strip()]
        self._tier2_verifier = tier2_verifier

    def _match_pattern(self, text: str) -> str | None:
        lower = text.lower()
        for pat in self._patterns:
            if pat in lower:
                return pat
        return None

    def evaluate_tier1(
        self,
        action: InputAction,
        *,
        uia_snapshot: UiaTreeSnapshot | None,
        virtual_screen: RectPx,
        action_hint: str = "",
    ) -> PolicyDecision:
        """Run `< 0.2 ms` deterministic policy rules over action payloads and UIA targets."""
        if hint_match := self._match_pattern(action_hint):
            return PolicyDecision(
                verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                tier=1,
                reason=f"Action description matched protected pattern '{hint_match}'",
                matched_pattern=hint_match,
            )

        if isinstance(action, TypeTextAction) and (text_match := self._match_pattern(action.text)):
            return PolicyDecision(
                verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                tier=1,
                reason=f"Typed text matched protected pattern '{text_match}'",
                matched_pattern=text_match,
            )

        if isinstance(action, WindowControlAction):
            # The same checks as a click on this control, or as typing this text.
            if action.operation == ControlOperation.SET_TEXT and (
                text_match := self._match_pattern(action.text)
            ):
                return PolicyDecision(
                    verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                    tier=1,
                    reason=f"Text matched protected pattern '{text_match}'",
                    matched_pattern=text_match,
                )
            target = action.node
            label = target.name or target.automation_id
            if node_match := self._match_pattern(f"{target.name} {target.automation_id}".strip()):
                return PolicyDecision(
                    verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                    tier=1,
                    reason=f"Target UI element '{label}' matched protected pattern '{node_match}'",
                    matched_pattern=node_match,
                    target_node_name=label,
                )
            if (
                action.operation == ControlOperation.ACTIVATE
                and target.control_type in ("Button", "MenuItem", "Hyperlink")
                and (commit_m := _HIGH_IMPACT_ACTION_WORD_RE.search(target.name.lower()))
            ):
                return PolicyDecision(
                    verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                    tier=1,
                    reason=(
                        f"Committing action button '{target.name}' ({commit_m.group(0)}) "
                        "requires human approval"
                    ),
                    matched_pattern=commit_m.group(0),
                    target_node_name=label,
                )

        if isinstance(action, KeyChordAction):
            upper_keys = tuple(k.strip().upper() for k in action.keys)
            for risky in DESTRUCTIVE_CHORDS:
                if all(req in upper_keys for req in risky):
                    chord_str = "+".join(risky)
                    return PolicyDecision(
                        verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                        tier=1,
                        reason=f"Destructive keyboard chord {chord_str} requires approval",
                        matched_pattern=chord_str,
                    )

        if isinstance(action, (ClickAction, DragAction, StrokePathAction, MouseButtonStateAction)):
            if isinstance(action, (ClickAction, MouseButtonStateAction)):
                x_n, y_n = action.x_norm, action.y_norm
            elif isinstance(action, DragAction):
                x_n, y_n = action.end_x_norm, action.end_y_norm
            else:
                x_n, y_n = action.points[-1]
            node = find_node_at_norm_point(uia_snapshot, virtual_screen, x_n, y_n)
            if node is not None:
                combined = f"{node.name} {node.automation_id}".strip()
                if node_match := self._match_pattern(combined):
                    return PolicyDecision(
                        verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                        tier=1,
                        reason=(
                            f"Target UI element '{node.name or node.automation_id}' "
                            f"matched protected pattern '{node_match}'"
                        ),
                        matched_pattern=node_match,
                        target_node_name=node.name or node.automation_id,
                    )
                if node.control_type in ("Button", "MenuItem", "Hyperlink") and (
                    commit_m := _HIGH_IMPACT_ACTION_WORD_RE.search(node.name.lower())
                ):
                    tok = commit_m.group(0)
                    return PolicyDecision(
                        verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                        tier=1,
                        reason=(f"Committing action button '{node.name}' ({tok}) requires human approval"),
                        matched_pattern=tok,
                        target_node_name=node.name or node.automation_id,
                    )

        return PolicyDecision(
            verdict=PolicyVerdict.ALLOW,
            tier=1,
            reason="Passed Tier-1 deterministic safety checks",
        )

    def evaluate_shell_command(self, command: str) -> PolicyDecision:
        """Inspect a shell/PowerShell command string against protected patterns."""
        if pat := self._match_pattern(command):
            return PolicyDecision(
                verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                tier=1,
                reason=f"Shell command matched protected pattern '{pat}'",
                matched_pattern=pat,
            )
        extra_risky = ("stop-process", "taskkill", "reg delete", "format-volume", "clear-content")
        lower = command.lower()
        for tok in extra_risky:
            if tok in lower:
                return PolicyDecision(
                    verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                    tier=1,
                    reason=f"Shell command contains destructive token '{tok}'",
                    matched_pattern=tok,
                )
        return PolicyDecision(
            verdict=PolicyVerdict.ALLOW,
            tier=1,
            reason="Passed Tier-1 shell safety check",
        )

    async def evaluate_async(
        self,
        action: InputAction,
        *,
        uia_snapshot: UiaTreeSnapshot | None,
        virtual_screen: RectPx,
        windows: list[WindowInfo] | None = None,
        action_hint: str = "",
        submit_or_paste: bool = False,
    ) -> PolicyDecision:
        """Evaluate the complete operation before any input reaches the target window."""
        terminal_input = isinstance(action, (TypeTextAction, KeyChordAction)) and any(
            w.is_foreground
            and w.process_name.casefold().removesuffix(".exe")
            in {
                "powershell",
                "powershell_ise",
                "pwsh",
                "cmd",
                "windowsterminal",
                "wt",
                "conhost",
                "bash",
                "wsl",
                "mintty",
                "wezterm-gui",
                "alacritty",
            }
            for w in windows or ()
        )
        if terminal_input and isinstance(action, (TypeTextAction, KeyChordAction)):
            command = action.text if isinstance(action, TypeTextAction) else "+".join(action.keys)
            shell = self.evaluate_shell_command(command)
            if shell.verdict != PolicyVerdict.ALLOW:
                return shell.model_copy(update={"explicit": True})
            if isinstance(action, TypeTextAction) and (submit_or_paste or "\n" in command or "\r" in command):
                return PolicyDecision(
                    verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                    tier=1,
                    explicit=True,
                    reason="Review terminal command before submitting or pasting",
                )
            if isinstance(action, KeyChordAction):
                keys = {key.upper().strip() for key in action.keys}
                if keys & {"ENTER", "RETURN"} or {"CTRL", "V"} <= keys or {"SHIFT", "INSERT"} <= keys:
                    return PolicyDecision(
                        verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
                        tier=1,
                        explicit=True,
                        reason="Review terminal input before submitting or pasting",
                    )

        t1 = self.evaluate_tier1(
            action,
            uia_snapshot=uia_snapshot,
            virtual_screen=virtual_screen,
            action_hint=action_hint,
        )
        if t1.verdict != PolicyVerdict.ALLOW:
            return t1.model_copy(update={"explicit": True}) if terminal_input else t1

        if isinstance(action, (MoveNormalizedAction, HoverAction, ScrollAction)):
            return t1
        if isinstance(action, KeyChordAction):
            chord_norm = tuple(sorted(k.strip().upper() for k in action.keys))
            if chord_norm in SAFE_NAVIGATION_CHORDS:
                return t1

        if self._tier2_verifier is not None:
            target_title = self._resolve_target_title(
                action, uia_snapshot=uia_snapshot, virtual_screen=virtual_screen, windows=windows
            )
            if (
                terminal_input
                or target_title is None
                or any(kw in target_title.lower() for kw in HIGH_RISK_WINDOW_KEYWORDS)
            ):
                decision = await self._tier2_verifier(STATIC_SAFETY_CACHE_PREFIX, action, uia_snapshot)
                return decision.model_copy(update={"explicit": True}) if terminal_input else decision

        return t1

    def _resolve_target_title(
        self,
        action: InputAction,
        *,
        uia_snapshot: UiaTreeSnapshot | None,
        virtual_screen: RectPx,
        windows: list[WindowInfo] | None,
    ) -> str | None:
        if isinstance(
            action,
            (
                ClickAction,
                DragAction,
                MoveNormalizedAction,
                ScrollAction,
                StrokePathAction,
                MouseButtonStateAction,
            ),
        ):
            if isinstance(action, DragAction):
                x_n, y_n = action.end_x_norm, action.end_y_norm
            elif isinstance(action, StrokePathAction):
                x_n, y_n = action.points[-1]
            else:
                x_n, y_n = action.x_norm, action.y_norm
            win = find_target_window_at_norm_point(windows, virtual_screen, x_n, y_n)
            if win is not None:
                return f"{win.title} {win.process_name}"
        if windows:
            fg = next((w for w in windows if w.is_foreground), None)
            if fg is not None:
                return f"{fg.title} {fg.process_name}"
        return uia_snapshot.window_title if uia_snapshot is not None else None
