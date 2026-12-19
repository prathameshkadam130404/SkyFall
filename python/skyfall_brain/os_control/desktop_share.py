"""Share one desktop between the user's live commands and a background task.

A background task works in its own window ("bound" window) and acts on it in two ways:

* **Without the pointer** (preferred): a click on a named control (button, link, list item,
  tab, check box, menu, combo box) becomes a UI Automation action on that control inside the
  bound window, and typing into a text field sets the field's text directly. These never move
  the mouse, send keys or change which window is in front, so they run while the user works
  in another window, even when the bound window is covered.
* **With the real mouse and keyboard** (drawing, keys like Enter, spots with no control): the
  task takes turns. It waits for the shared input lock, which live commands hold for their
  whole batch, then brings its window back to the front if a live command moved focus, or
  stops cleanly if that window is gone.

Its screen frames show the bound window drawn on top at its own place (the daemon renders the
window itself), so the planner sees its window even while another one covers it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from skyfall_brain.proto import (
    ClickAction,
    ControlOperation,
    FramePacket,
    InputAction,
    KeyChordAction,
    MouseButton,
    RectPx,
    TypeTextAction,
    UiaNode,
    WindowControlAction,
    WindowInfo,
    WindowOperation,
)

WINDOW_GONE = "Paused: the window this task was using is no longer available."

# Controls a click can drive through UI Automation instead of the pointer.
ACTIONABLE = frozenset(
    {
        "Button",
        "Hyperlink",
        "MenuItem",
        "SplitButton",
        "CheckBox",
        "ListItem",
        "TreeItem",
        "RadioButton",
        "TabItem",
        "DataItem",
        "ComboBox",
    }
)
TEXT_FIELDS = frozenset({"Edit"})
_CLEAR_KEYS = ({"CTRL", "A"}, {"BACKSPACE"}, {"DELETE"})


def control_at(nodes: list[UiaNode], hwnd: int, px: int, py: int) -> UiaNode | None:
    """The smallest enabled, identifiable control of window `hwnd` under the pixel."""
    hits = [
        n
        for n in nodes
        if n.window_hwnd == hwnd
        and n.is_enabled
        and (n.control_type in ACTIONABLE or n.control_type in TEXT_FIELDS)
        and (n.name.strip() or n.automation_id.strip())
        and n.bounds.x <= px < n.bounds.x + n.bounds.width
        and n.bounds.y <= py < n.bounds.y + n.bounds.height
    ]
    return min(hits, key=lambda n: n.bounds.width * n.bounds.height) if hits else None


class SharedDesktopIpc:
    """IPC view for a background task: no-pointer actions run freely, real input takes turns."""

    background_capable = True

    def __init__(
        self,
        ipc: Any,
        *,
        input_lock: asyncio.Lock,
        foreground_epoch: Callable[[], int],
        virtual_screen: Callable[[], RectPx],
        on_input: Callable[[], None] | None = None,
    ) -> None:
        self._ipc = ipc
        self._lock = input_lock
        self._epoch = foreground_epoch
        self._vscreen = virtual_screen
        self._on_input = on_input
        self._seen_epoch = foreground_epoch()
        self._own: WindowInfo | None = None
        # A click on a text field is held back: the text that follows is set directly.
        self._pending_field: tuple[UiaNode, ClickAction] | None = None
        self._field_cleared = False
        # The field whose text was last set without focus; a following key needs it focused.
        self._set_field: tuple[UiaNode, ClickAction] | None = None
        self.quiet_actions = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ipc, name)

    def bind_window(self, window: WindowInfo) -> None:
        """The window this task works in."""
        self._own = window

    async def request_frame(self, timeout_s: float = 3.0) -> FramePacket:
        """A full frame with the task's own window drawn on top, as if it were in front."""
        if self._own is None:
            frame: FramePacket = await self._ipc.request_frame(timeout_s=timeout_s)
            return frame
        drawn: FramePacket = await self._ipc.request_frame_ex(
            max_width=0, include_cursor=False, front_hwnd=self._own.hwnd, timeout_s=timeout_s
        )
        return drawn

    # ------------------------------------------------------------------ input

    async def execute_input(self, action: InputAction, **kwargs: Any) -> tuple[bool, str | None]:
        quiet = await self._without_pointer(action, **kwargs)
        if quiet is not None:
            self._note_input()
            return quiet
        replay: list[InputAction] = []
        if self._pending_field is not None:
            # Real input follows a held field click: focus the field for real first.
            replay.append(self._pending_field[1])
            if self._field_cleared:
                replay.extend([KeyChordAction(keys=["CTRL", "A"]), KeyChordAction(keys=["BACKSPACE"])])
            self._pending_field = None
            self._field_cleared = False
        elif self._set_field is not None and isinstance(action, KeyChordAction):
            replay.append(self._set_field[1])
        self._set_field = None
        async with self._lock:
            if not await self._reclaim_window():
                return False, WINDOW_GONE
            for earlier in replay:
                ok, err = await self._ipc.execute_input(earlier, **kwargs)
                if not ok:
                    return ok, err
            result: tuple[bool, str | None] = await self._ipc.execute_input(action, **kwargs)
            await self._note_own_window()
        self._note_input()
        return result

    async def _without_pointer(self, action: InputAction, **kwargs: Any) -> tuple[bool, str | None] | None:
        """Run `action` through UI Automation if it can be; None means it needs real input."""
        own = self._own
        if own is None:
            return None
        if isinstance(action, ClickAction):
            if action.button != MouseButton.LEFT or action.count != 1 or action.modifiers:
                return None
            node = await self._control_at(own, action.x_norm, action.y_norm)
            if node is None:
                return None
            self._set_field = None
            if node.control_type in TEXT_FIELDS:
                self._pending_field = (node, action)
                self._field_cleared = False
                return True, None
            ok, _err = await self._ipc.execute_input(
                WindowControlAction(
                    node=node, process_id=own.process_id, operation=ControlOperation.ACTIVATE
                ),
                **kwargs,
            )
            if ok:
                self.quiet_actions += 1
                return True, None
            return None
        if self._pending_field is None:
            return None
        if isinstance(action, KeyChordAction) and {k.strip().upper() for k in action.keys} in _CLEAR_KEYS:
            # Setting the text replaces it anyway.
            self._field_cleared = True
            return True, None
        if isinstance(action, TypeTextAction) and self._field_cleared:
            node, click = self._pending_field
            ok, _err = await self._ipc.execute_input(
                WindowControlAction(
                    node=node,
                    process_id=own.process_id,
                    operation=ControlOperation.SET_TEXT,
                    text=action.text,
                ),
                **kwargs,
            )
            if ok:
                self._pending_field = None
                self._field_cleared = False
                self._set_field = (node, click)
                self.quiet_actions += 1
                return True, None
        return None

    async def _control_at(self, own: WindowInfo, x_norm: float, y_norm: float) -> UiaNode | None:
        try:
            snap = await self._ipc.request_uia_snapshot(
                foreground_only=False, target_hwnd=own.hwnd, timeout_s=2.0
            )
        except (TimeoutError, RuntimeError, OSError):
            return None
        px, py = self._vscreen().norm_to_px(x_norm, y_norm)
        return control_at(list(snap.nodes), own.hwnd, px, py)

    async def manage_window(
        self, operation: WindowOperation, **kwargs: Any
    ) -> tuple[bool, WindowInfo | None, str | None]:
        async with self._lock:
            result: tuple[bool, WindowInfo | None, str | None] = await self._ipc.manage_window(
                operation, **kwargs
            )
            ok, matched, _ = result
            if ok and matched is not None and operation == WindowOperation.FOCUS:
                self._own = matched
            self._seen_epoch = self._epoch()
        self._note_input()
        return result

    def _note_input(self) -> None:
        if self._on_input is not None:
            self._on_input()

    async def _reclaim_window(self) -> bool:
        """Bring the task's window back if a live command acted since the task's last input."""
        if self._epoch() == self._seen_epoch or self._own is None:
            self._seen_epoch = self._epoch()
            return True
        windows: list[WindowInfo] = await self._ipc.list_windows()
        if not any(w.hwnd == self._own.hwnd for w in windows):
            return False
        front = next((w for w in windows if w.is_foreground), None)
        if front is None or front.hwnd != self._own.hwnd:
            ok, _, _ = await self._ipc.manage_window(WindowOperation.FOCUS, target_hwnd=self._own.hwnd)
            if not ok:
                return False
            await asyncio.sleep(0.12)
        self._seen_epoch = self._epoch()
        return True

    async def _note_own_window(self) -> None:
        """With no bound window yet, the window in front after the task's input is its window."""
        try:
            windows: list[WindowInfo] = await self._ipc.list_windows()
        except (TimeoutError, RuntimeError, OSError):
            return
        front = next((w for w in windows if w.is_foreground), None)
        if front is not None and self._own is None:
            self._own = front
        self._seen_epoch = self._epoch()
