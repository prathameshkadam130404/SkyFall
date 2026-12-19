"""Tests for the Two-Tier Synchronous `PolicyGuard` and implicit prefix cache floor."""

from __future__ import annotations

import pytest

from skyfall_brain.config import load_config
from skyfall_brain.proto import (
    ClickAction,
    KeyChordAction,
    MouseButton,
    RectPx,
    TypeTextAction,
    UiaNode,
    UiaTreeSnapshot,
)
from skyfall_brain.safety.policy_guard import (
    STATIC_SAFETY_CACHE_PREFIX,
    PolicyDecision,
    PolicyGuard,
    PolicyVerdict,
)


def _sample_uia(window_title: str = "Explorer") -> UiaTreeSnapshot:
    return UiaTreeSnapshot(
        timestamp_ms=1,
        window_title=window_title,
        process_id=100,
        nodes=[
            UiaNode(
                id=1,
                name="Open Settings",
                automation_id="btnSettings",
                control_type="Button",
                bounds=RectPx(x=100, y=100, width=120, height=40),
                is_enabled=True,
            ),
            UiaNode(
                id=2,
                name="Delete Permanently",
                automation_id="btnDelete",
                control_type="Button",
                bounds=RectPx(x=400, y=100, width=140, height=40),
                is_enabled=True,
            ),
        ],
    )


def test_static_prefix_meets_gemini4_4096_token_cache_floor() -> None:
    # 16,500+ chars easily clears 4,096 tokens (~4 chars/token) for implicit caching.
    assert len(STATIC_SAFETY_CACHE_PREFIX) >= 16_500


def test_tier1_allows_benign_click_and_blocks_destructive_targets() -> None:
    cfg = load_config()
    guard = PolicyGuard(cfg.safety)
    vscreen = RectPx(x=0, y=0, width=1920, height=1080)
    snap = _sample_uia()

    # Click inside "Open Settings" (center ~160, 120 -> x_norm ~83, y_norm ~111)
    benign = guard.evaluate_tier1(
        ClickAction(button=MouseButton.LEFT, count=1, x_norm=83.0, y_norm=111.0),
        uia_snapshot=snap,
        virtual_screen=vscreen,
    )
    assert benign.verdict == PolicyVerdict.ALLOW

    # Click inside "Delete Permanently" (center ~470, 120 -> x_norm ~245, y_norm ~111)
    risky_click = guard.evaluate_tier1(
        ClickAction(button=MouseButton.LEFT, count=1, x_norm=245.0, y_norm=111.0),
        uia_snapshot=snap,
        virtual_screen=vscreen,
    )
    assert risky_click.verdict == PolicyVerdict.REQUIRE_CONFIRMATION
    assert risky_click.tier == 1

    # Shell deletion text and Shift+Delete chord must require confirmation.
    risky_text = guard.evaluate_tier1(
        TypeTextAction(text="Remove-Item -Recurse D:\\temp"),
        uia_snapshot=snap,
        virtual_screen=vscreen,
    )
    assert risky_text.verdict == PolicyVerdict.REQUIRE_CONFIRMATION

    risky_chord = guard.evaluate_tier1(
        KeyChordAction(keys=["SHIFT", "DELETE"]),
        uia_snapshot=snap,
        virtual_screen=vscreen,
    )
    assert risky_chord.verdict == PolicyVerdict.REQUIRE_CONFIRMATION


@pytest.mark.asyncio
async def test_tier2_verifier_invoked_for_high_risk_windows() -> None:
    cfg = load_config()
    called = False

    async def _mock_tier2(
        prefix: str,
        action: object,
        snap: UiaTreeSnapshot | None,
    ) -> PolicyDecision:
        nonlocal called
        called = True
        assert prefix == STATIC_SAFETY_CACHE_PREFIX
        assert snap is not None
        return PolicyDecision(
            verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
            tier=2,
            reason="PowerShell execution requires user review",
        )

    guard = PolicyGuard(cfg.safety, tier2_verifier=_mock_tier2)
    snap = _sample_uia(window_title="Windows PowerShell")
    dec = await guard.evaluate_async(
        TypeTextAction(text="Get-Process"),
        uia_snapshot=snap,
        virtual_screen=RectPx(x=0, y=0, width=1920, height=1080),
    )
    assert called is True
    assert dec.tier == 2
    assert dec.verdict == PolicyVerdict.REQUIRE_CONFIRMATION
