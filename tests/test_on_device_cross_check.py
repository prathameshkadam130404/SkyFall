"""An on-device crop answer is checked against the whole screen before SkyFall clicks it.

The crop comes from the Live model's box guess. When that guess is off, the crop does not show
the target, and the on-device model still points at something in it. No desktop is touched."""

from __future__ import annotations

import pytest

from skyfall_brain.config import GroundingConfig
from skyfall_brain.os_control.grounding_lanes import BoxHint, ResolvedPoint, crop_window
from skyfall_brain.providers.visual_grounder import VisualTargetResult
from test_grounding_lanes import VSCREEN, FakeGrounder, _absent, _found, _hint_px, _lanes

ON_DEVICE = "ondevice:MAI-UI-2B"


def _local_for(window_hint: BoxHint, gx: float, gy: float) -> tuple[float, float]:
    """Local 0..1000 coordinates inside the crop built for `window_hint` that map to (gx, gy)."""
    win = crop_window(window_hint, VSCREEN.width, VSCREEN.height, GroundingConfig())
    px = gx / 1000 * (VSCREEN.width - 1)
    py = gy / 1000 * (VSCREEN.height - 1)
    return (px - win.left) / (win.width - 1) * 1000, (py - win.top) / (win.height - 1) * 1000


class CheckingGrounder(FakeGrounder):
    """Crop answers come from the on-device model; the whole screen and cloud are scripted."""

    def __init__(
        self,
        crop: VisualTargetResult,
        whole: tuple[float, float] | None,
        arbiter: tuple[float, float] | None = None,
        cloud: tuple[float, float] | None = None,
    ) -> None:
        super().__init__(crop=crop)
        self.whole = whole
        self.arbiter = arbiter
        self.cloud = cloud
        self.on_device_calls = 0
        self.cloud_calls = 0

    async def on_device_only(self, image: bytes, target: str, /) -> VisualTargetResult | None:
        self.on_device_calls += 1
        return _found(*self.whole, backend=ON_DEVICE) if self.whole else None

    async def cloud_only(self, image: bytes, target: str, /, *, refine: bool = True) -> VisualTargetResult:
        self.cloud_calls += 1
        if self.cloud_calls == 1 and not refine:
            return _found(*self.arbiter, backend="cloud") if self.arbiter else _absent()
        return _found(*self.cloud, backend="cloud") if self.cloud else _absent()


def _setup() -> tuple[BoxHint, tuple[float, float]]:
    hint = _hint_px(VSCREEN, 900, 500, 60, 40)
    win = crop_window(hint, VSCREEN.width, VSCREEN.height, GroundingConfig())
    return hint, win.to_global(500.0, 500.0)


def _both(a: tuple[float, float], b: tuple[float, float]) -> BoxHint:
    return BoxHint(
        ymin=min(a[1], b[1]) - 40,
        xmin=min(a[0], b[0]) - 40,
        ymax=max(a[1], b[1]) + 40,
        xmax=max(a[0], b[0]) + 40,
    )


FAR = (60.0, 900.0)
"""Bottom left: outside the crop around the hint."""


async def _run(grounder: CheckingGrounder, hint: BoxHint) -> ResolvedPoint:
    outcome = await _lanes(grounder=grounder).slow("download icon", hint=hint, window_query=None)
    assert outcome.point is not None
    return outcome.point


@pytest.mark.asyncio
async def test_matching_whole_screen_answer_keeps_the_crop_answer() -> None:
    hint, crop_point = _setup()
    grounder = CheckingGrounder(_found(500, 500, ON_DEVICE), whole=(crop_point[0] + 5, crop_point[1] - 5))
    point = await _run(grounder, hint)
    assert point.source.endswith("+checked") and abs(point.x_norm - crop_point[0]) < 1
    assert grounder.cloud_calls == 0


@pytest.mark.asyncio
async def test_a_crop_answer_away_from_where_the_model_looked_yields_to_the_whole_screen() -> None:
    hint, _ = _setup()
    grounder = CheckingGrounder(_found(30, 30, ON_DEVICE), whole=FAR)
    point = await _run(grounder, hint)
    assert point.source.endswith("+whole") and grounder.cloud_calls == 0
    assert abs(point.x_norm - FAR[0]) < 1 and abs(point.y_norm - FAR[1]) < 1


@pytest.mark.asyncio
async def test_a_whole_screen_answer_inside_the_crop_does_not_overrule_it() -> None:
    hint, crop_point = _setup()
    grounder = CheckingGrounder(_found(500, 500, ON_DEVICE), whole=(crop_point[0] + 40, crop_point[1]))
    point = await _run(grounder, hint)
    assert point.source.endswith("+inside") and grounder.cloud_calls == 0


@pytest.mark.asyncio
async def test_two_plausible_answers_are_settled_by_the_cloud() -> None:
    hint, crop_point = _setup()
    grounder = CheckingGrounder(
        _found(500, 500, ON_DEVICE), whole=FAR, arbiter=_local_for(_both(crop_point, FAR), *FAR)
    )
    point = await _run(grounder, hint)
    assert point.source.endswith("+whole") and grounder.cloud_calls == 1
    assert abs(point.x_norm - FAR[0]) < 3 and abs(point.y_norm - FAR[1]) < 3


@pytest.mark.asyncio
async def test_when_the_cloud_sees_neither_the_crop_answer_stands() -> None:
    hint, crop_point = _setup()
    grounder = CheckingGrounder(_found(500, 500, ON_DEVICE), whole=FAR, arbiter=None)
    point = await _run(grounder, hint)
    assert point.source.endswith("+hint") and grounder.cloud_calls == 1
    assert abs(point.x_norm - crop_point[0]) < 1


@pytest.mark.asyncio
async def test_cloud_crop_answers_are_not_cross_checked() -> None:
    hint, _ = _setup()
    grounder = CheckingGrounder(_found(500, 500, "gemini"), whole=(10.0, 10.0))
    await _run(grounder, hint)
    assert grounder.on_device_calls == 0
