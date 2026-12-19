"""What the executor sees and how it learns what its actions did.

Two pure building blocks of the executor pipeline:

- **Numbered controls.** The front window's accessibility tree becomes a short list of the
  controls a person could use, each with a number (`ref`). The executor acts on `ref` 12 instead
  of describing "the blue Send button": no grounding model runs, the click lands on the
  control's own bounds, and the control can be invoked through UI Automation. Screens the tree
  cannot see (canvases, DAW timelines, 3D viewports, games) still use the screenshot and
  vision grounding.
- **Effects.** A small snapshot before an input and another after it (windows, the front
  window's title, a downscaled grey screen) say what visibly changed: a window opened or
  closed, the front window or its title changed, the area at the click changed, or nothing
  changed at all. The model then knows instead of guessing whether a step worked.

Nothing here touches the desktop; the orchestrator supplies frames, windows and UIA nodes.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from skyfall_brain.proto import RectPx, UiaNode, WindowInfo

ACTIONABLE_ROLES = frozenset(
    {
        "Button",
        "SplitButton",
        "Hyperlink",
        "MenuItem",
        "TabItem",
        "ListItem",
        "TreeItem",
        "DataItem",
        "CheckBox",
        "RadioButton",
        "ComboBox",
        "Edit",
        "Slider",
        "Spinner",
        "Document",
    }
)
"""UI Automation control types a person clicks, types into or changes."""
TYPEABLE_ROLES = frozenset({"Edit", "ComboBox", "Document"})
FILLABLE_ROLES = frozenset({"Edit", "ComboBox", "Spinner"})
"""Form fields the `fill` step sets: text boxes, drop-down lists and number boxes."""
MAX_CONTROLS = 90
NAME_CHARS = 60
MIN_SIDE_PX = 4
PROBE_WIDTH = 320
"""Width of the grey screen used for change detection (small: fast and blind to JPEG noise)."""
BLOCK_PX = 8
BLOCK_DIFF = 14.0
"""Mean grey difference (0-255) above which an 8x8 block counts as changed."""
NEAR_RADIUS = 0.12
"""Half-size of the area around an action point, as a share of the screen width."""
NEAR_CHANGED = 0.04
SCREEN_CHANGED = 0.01


@dataclass(frozen=True, slots=True)
class Control:
    ref: int
    name: str
    role: str
    bounds: RectPx
    window_hwnd: int
    automation_id: str = ""
    label: str = ""
    """The element's own name (or automation id) exactly as UI Automation reports it, which is
    what activation re-checks the control against."""
    focused: bool = False
    selected: bool = False
    value: str | None = None
    """What a text field or combo box holds now (None when UI Automation does not say)."""
    node: UiaNode | None = None
    """The element as UI Automation reported it, for acting on it without the pointer."""

    @property
    def typeable(self) -> bool:
        return self.role in TYPEABLE_ROLES


def _on_screen(bounds: RectPx, vscreen: RectPx) -> bool:
    if bounds.width < MIN_SIDE_PX or bounds.height < MIN_SIDE_PX:
        return False
    return (
        bounds.x + bounds.width > vscreen.x
        and bounds.y + bounds.height > vscreen.y
        and bounds.x < vscreen.x + vscreen.width
        and bounds.y < vscreen.y + vscreen.height
    )


def controls_from_nodes(
    nodes: Iterable[UiaNode], vscreen: RectPx, *, limit: int = MAX_CONTROLS
) -> list[Control]:
    """The usable controls in reading order (top to bottom, then left to right), numbered from 1.

    Unnamed controls are kept only when they take text (an empty search box still matters).
    The same control reported twice (same role, name and bounds) is listed once.
    """
    seen: set[tuple[str, str, int, int, int, int]] = set()
    picked: list[UiaNode] = []
    for node in nodes:
        if node.control_type not in ACTIONABLE_ROLES or not node.is_enabled:
            continue
        name = " ".join(node.name.split())
        if not name and node.control_type not in TYPEABLE_ROLES:
            continue
        if not _on_screen(node.bounds, vscreen):
            continue
        b = node.bounds
        key = (node.control_type, name.casefold(), b.x, b.y, b.width, b.height)
        if key in seen:
            continue
        seen.add(key)
        picked.append(node)
    # Rows: controls whose tops are within half a typical line share a row.
    picked.sort(key=lambda n: (round(n.bounds.y / 12), n.bounds.x))
    out: list[Control] = []
    for index, node in enumerate(picked[:limit], start=1):
        out.append(
            Control(
                ref=index,
                name=" ".join(node.name.split())[:NAME_CHARS],
                role=node.control_type,
                bounds=node.bounds,
                window_hwnd=node.window_hwnd,
                automation_id=node.automation_id,
                label=node.name or node.automation_id,
                focused=node.has_keyboard_focus,
                selected=bool(node.is_selected),
                value=node.value,
                node=node,
            )
        )
    return out


def norm_box(bounds: RectPx, vscreen: RectPx) -> tuple[int, int, int, int]:
    """[ymin, xmin, ymax, xmax] on 0-1000 of the whole-desktop screenshot."""
    w = max(1, vscreen.width - 1)
    h = max(1, vscreen.height - 1)

    def nx(px: int) -> int:
        return max(0, min(1000, round((px - vscreen.x) * 1000 / w)))

    def ny(px: int) -> int:
        return max(0, min(1000, round((px - vscreen.y) * 1000 / h)))

    return (ny(bounds.y), nx(bounds.x), ny(bounds.y + bounds.height), nx(bounds.x + bounds.width))


def center_norm(bounds: RectPx, vscreen: RectPx) -> tuple[float, float]:
    """(x_norm, y_norm) of the middle of `bounds`, 0-1000 of the virtual desktop."""
    w = max(1, vscreen.width - 1)
    h = max(1, vscreen.height - 1)
    cx = bounds.x + bounds.width / 2.0
    cy = bounds.y + bounds.height / 2.0
    return (
        max(0.0, min(1000.0, (cx - vscreen.x) * 1000.0 / w)),
        max(0.0, min(1000.0, (cy - vscreen.y) * 1000.0 / h)),
    )


def render_controls(controls: Sequence[Control], vscreen: RectPx) -> str:
    """One line per control: `[12] Button "Send" box=[y1,x1,y2,x2]` (+ focused / selected), and
    for a field what it holds now: `[3] Edit "Last Name*" box=[...] value="Kadam"`."""
    lines = []
    for c in controls:
        flags = (" focused" if c.focused else "") + (" selected" if c.selected else "")
        name = f' "{c.name}"' if c.name else " (empty)"
        box = ",".join(str(v) for v in norm_box(c.bounds, vscreen))
        held = ""
        if c.value is not None and c.value != c.name:
            held = f" value={json.dumps(c.value, ensure_ascii=False)}"
        lines.append(f"[{c.ref}] {c.role}{name} box=[{box}]{held}{flags}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- effects


@dataclass(frozen=True, slots=True)
class ScreenProbe:
    """The parts of the desktop an action can visibly change."""

    windows: tuple[tuple[int, str, str], ...]
    """(hwnd, process, title) of every listed window."""
    front_hwnd: int
    front_title: str
    grey: NDArray[np.float32] | None


@dataclass(frozen=True, slots=True)
class Effect:
    changed: bool | None
    """None when there was nothing to compare (no frame): unknown, not unchanged."""
    text: str


def grey_from_jpeg(data: bytes) -> NDArray[np.float32] | None:
    """A PROBE_WIDTH-wide grey copy of a JPEG frame, or None when it cannot be read."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            grey = img.convert("L")
            if grey.width != PROBE_WIDTH:
                height = max(1, round(grey.height * PROBE_WIDTH / grey.width))
                grey = grey.resize((PROBE_WIDTH, height), Image.Resampling.BILINEAR)
            return np.asarray(grey, dtype=np.float32)
    except (OSError, ValueError):
        return None


def make_probe(windows: Sequence[WindowInfo], grey: NDArray[np.float32] | None) -> ScreenProbe:
    front = next((w for w in windows if w.is_foreground), None)
    return ScreenProbe(
        windows=tuple(
            (w.hwnd, w.process_name, w.title)
            for w in windows
            if not w.is_overlay and not w.is_minimized and w.title.strip()
        ),
        front_hwnd=front.hwnd if front is not None else 0,
        front_title=front.title if front is not None else "",
        grey=grey,
    )


def _changed_blocks(a: NDArray[np.float32], b: NDArray[np.float32]) -> NDArray[np.bool_] | None:
    if a.shape != b.shape:
        return None
    rows, cols = a.shape[0] // BLOCK_PX, a.shape[1] // BLOCK_PX
    if rows == 0 or cols == 0:
        return None
    diff = np.abs(a[: rows * BLOCK_PX, : cols * BLOCK_PX] - b[: rows * BLOCK_PX, : cols * BLOCK_PX])
    means = diff.reshape(rows, BLOCK_PX, cols, BLOCK_PX).mean(axis=(1, 3))
    result: NDArray[np.bool_] = means > BLOCK_DIFF
    return result


def _short(title: str) -> str:
    title = " ".join(title.split())
    return title if len(title) <= 60 else title[:57] + "..."


def describe_effect(
    before: ScreenProbe, after: ScreenProbe, point: tuple[float, float] | None = None
) -> Effect:
    """What visibly changed between two probes. `point` is the action's (x_norm, y_norm)."""
    notes: list[str] = []
    old = {h: (p, t) for h, p, t in before.windows}
    new = {h: (p, t) for h, p, t in after.windows}
    opened = [f"{new[h][0]} '{_short(new[h][1])}'" for h in new if h not in old]
    closed = [f"{old[h][0]} '{_short(old[h][1])}'" for h in old if h not in new]
    if opened:
        notes.append("opened " + ", ".join(opened[:3]))
    if closed:
        notes.append("closed " + ", ".join(closed[:3]))
    if after.front_hwnd != before.front_hwnd and not opened:
        notes.append(
            f"front window now '{_short(after.front_title)}'" if after.front_hwnd else "no window in front"
        )
    elif after.front_hwnd == before.front_hwnd and after.front_title != before.front_title:
        notes.append(f"title now '{_short(after.front_title)}'")
    blocks = (
        _changed_blocks(before.grey, after.grey)
        if before.grey is not None and after.grey is not None
        else None
    )
    if blocks is not None:
        share = float(blocks.mean())
        near_share = 0.0
        if point is not None:
            rows, cols = blocks.shape
            cx, cy = point[0] / 1000.0 * cols, point[1] / 1000.0 * rows
            r = max(1.0, NEAR_RADIUS * cols)
            x0, x1 = max(0, int(cx - r)), min(cols, int(cx + r) + 1)
            y0, y1 = max(0, int(cy - r)), min(rows, int(cy + r) + 1)
            if x1 > x0 and y1 > y0:
                near_share = float(blocks[y0:y1, x0:x1].mean())
        if near_share >= NEAR_CHANGED:
            notes.append("the area at the action changed")
        if share >= 0.5:
            notes.append("most of the screen changed")
        elif share >= SCREEN_CHANGED and near_share < NEAR_CHANGED:
            notes.append(f"{round(share * 100)}% of the screen changed")
    if notes:
        return Effect(True, "; ".join(notes))
    if blocks is None:
        return Effect(None, "unconfirmed: no screen to compare; check the next screenshot")
    return Effect(False, "nothing visible changed")
