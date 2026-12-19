"""Subscription-backed deep workflow planners (Claude Code OAuth, Codex OAuth, Gemini Carbon)."""

from __future__ import annotations

import shutil

from google import genai
from google.genai import types

from skyfall_brain.providers.model_router import claude_command, run_cli


class SubscriptionPlannerBridge:
    """Routes complex multi-step workflows (e.g. Blender `bpy` scripts) to authenticated CLIs."""

    def __init__(
        self,
        *,
        client: genai.Client | None = None,
        gemini_planner_model: str = "gemini-4-carbon",
    ) -> None:
        self._client = client
        self._gemini_planner_model = gemini_planner_model
        self._claude_bin = shutil.which("claude")
        self._codex_bin = shutil.which("codex")

    @property
    def available_planners(self) -> list[str]:
        """List detected local OAuth planner CLIs and cloud fallback."""
        planners: list[str] = []
        if self._claude_bin:
            planners.append("claude_code_oauth")
        if self._codex_bin:
            planners.append("codex_oauth")
        if self._client is not None:
            planners.append(self._gemini_planner_model)
        return planners

    async def plan_workflow(
        self,
        goal: str,
        *,
        desktop_context: str,
        preferred: str = "auto",
        timeout_s: float = 30.0,
    ) -> dict[str, object]:
        """Decompose a complex cross-app or scripting task into executable desktop steps."""
        prompt = (
            "You are SkyFall's Deep Workflow Planner. Produce a concise, numbered execution plan "
            "using only SkyFall's 9 desktop tools and their arguments: "
            "`click`(target, box_2d, button, count, modifiers, window_query), "
            "`type_text`(text, purpose=search|text, target, box_2d, press_enter, clear_first, "
            "window_query), `press_keys`(keys, window_query), "
            "`scroll`(direction, amount, target, box_2d, continuous, window_query), "
            "`drag`(from_target, from_box_2d, to_target, to_box_2d, path_norm, button, modifiers, "
            "window_query), `point_at`(target, box_2d, kind=circle|arrow|box|pointer|note|guide|"
            "read|ink, label, shape, color, strokes), `manage_app`(operation, destination="
            "website|folder|app, name, window_query), `set_panel_style`(...) and "
            "`run_complex_task`(goal, app_name). "
            "Every target is a short description using the element's exact visible text; add "
            "box_2d=[ymin, xmin, ymax, xmax] (0-1000 on the latest screen frame) whenever the "
            "target is visible, never raw pixel coordinates. Plan from what the desktop context "
            "shows: click items that are already visible instead of searching for them; search "
            "only for items that are not shown. `manage_app` operations are "
            "open/focus/minimize/maximize/close/close_tab/snap_left/snap_right/snap_top_left/"
            "snap_top_right/snap_bottom_left/snap_bottom_right/list_tabs/inspect/select_tab/"
            "youtube_search/show_desktop/dismiss_overlay/list.\n"
            f"DESKTOP CONTEXT:\n{desktop_context}\n\nUSER GOAL:\n{goal}\n"
        )

        if preferred in ("auto", "claude") and self._claude_bin:
            result = await run_cli(
                claude_command(self._claude_bin, tools="", add_dir=None),
                stdin_text=prompt,
                timeout_s=timeout_s,
            )
            if result.ok:
                return {"ok": True, "planner": "claude_code_oauth", "plan": result.text}

        if preferred in ("auto", "codex") and self._codex_bin:
            result = await run_cli([self._codex_bin, "exec", "-"], stdin_text=prompt, timeout_s=timeout_s)
            if result.ok:
                return {"ok": True, "planner": "codex_oauth", "plan": result.text}

        if self._client is not None:
            try:
                resp = await self._client.aio.models.generate_content(
                    model=self._gemini_planner_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=0.2),
                )
                return {
                    "ok": True,
                    "planner": self._gemini_planner_model,
                    "plan": (resp.text or "").strip(),
                }
            except Exception as exc:
                return {"ok": False, "planner": self._gemini_planner_model, "error": str(exc)}

        return {"ok": False, "planner": "none", "error": "No planner backend available"}
