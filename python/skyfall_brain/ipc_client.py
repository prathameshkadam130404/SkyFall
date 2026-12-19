"""Authenticated async IPC client for communicating with `skyfall-daemon`."""

from __future__ import annotations

import asyncio
import contextlib
import math
import struct
import time
from collections.abc import AsyncIterator
from pathlib import Path

from skyfall_brain.config import SkyFallConfig, load_config
from skyfall_brain.proto import (
    ACTION_SPEED_MULTIPLIER_MAX,
    ACTION_SPEED_MULTIPLIER_MIN,
    MAX_WIRE_FRAME_BYTES,
    PROTOCOL_VERSION,
    AuthAck,
    AuthAckMsg,
    AuthHello,
    AuthHelloMsg,
    ElementAtPointMsg,
    FramePacket,
    FramePacketMsg,
    InputAction,
    InputResultMsg,
    ManageWindowMsg,
    ManageWindowPayload,
    OcrRegionSnapshotMsg,
    OcrRegionSnapshotPayload,
    OcrSnapshotMsg,
    OcrSnapshotPayload,
    OverlayCommand,
    OverlayCommandMsg,
    PingMsg,
    PingPayload,
    PongMsg,
    ProtocolError,
    RectPx,
    RequestElementAtPointMsg,
    RequestElementAtPointPayload,
    RequestFrameExMsg,
    RequestFrameExPayload,
    RequestFrameMsg,
    RequestOcrRegionMsg,
    RequestOcrRegionPayload,
    RequestOcrSnapshotMsg,
    RequestUiaSnapshotMsg,
    RequestUiaSnapshotPayload,
    RequestWindowListMsg,
    ResumeSessionEvent,
    SafetyInterrupt,
    SafetyInterruptMsg,
    SetActionSpeedMsg,
    SetActionSpeedPayload,
    SetTakeoverWatchMsg,
    SetTakeoverWatchPayload,
    UiaNode,
    UiaTreeSnapshot,
    UiaTreeSnapshotMsg,
    WindowActionResultMsg,
    WindowInfo,
    WindowListSnapshotMsg,
    WindowOperation,
    WireMessage,
    decode_body,
    encode_framed,
)


class DaemonClientError(RuntimeError):
    """Raised on connection, authentication, or RPC failures with `skyfall-daemon`."""


class SkyFallIpcClient:
    """Async client over `127.0.0.1` length-prefixed MessagePack stream."""

    def __init__(self, config: SkyFallConfig | None = None) -> None:
        self._config = config or load_config()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._rx_task: asyncio.Task[None] | None = None
        self._auth_ack: AuthAck | None = None
        self._next_req_id: int = 1
        self._frames: asyncio.Queue[FramePacket] = asyncio.Queue(maxsize=32)
        self._pending_uia: dict[int, asyncio.Future[UiaTreeSnapshot]] = {}
        self._pending_ocr_region: dict[int, asyncio.Future[OcrRegionSnapshotPayload]] = {}
        self._windows: asyncio.Queue[list[WindowInfo]] = asyncio.Queue(maxsize=16)
        self._ocr: asyncio.Queue[OcrSnapshotPayload] = asyncio.Queue(maxsize=16)
        self._interrupts: asyncio.Queue[SafetyInterrupt | None] = asyncio.Queue()
        self._pongs: asyncio.Queue[int] = asyncio.Queue(maxsize=16)
        self._pending_input: dict[int, asyncio.Future[tuple[bool, str | None]]] = {}
        self._pending_win: dict[int, asyncio.Future[tuple[bool, WindowInfo | None, str | None]]] = {}
        self._pending_element: dict[int, asyncio.Future[tuple[UiaNode | None, int]]] = {}
        self._ping_lock = asyncio.Lock()
        self._frame_lock = asyncio.Lock()
        self._win_lock = asyncio.Lock()
        self._ocr_lock = asyncio.Lock()

    @property
    def auth_ack(self) -> AuthAck | None:
        """Return handshake details received from `skyfall-daemon`."""
        return self._auth_ack

    async def connect(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        token_path: Path | None = None,
    ) -> AuthAck:
        """Open TCP connection to `skyfall-daemon` and complete `AuthHello`/`AuthAck`."""
        target_host = host or self._config.ipc.host
        if target_host != "127.0.0.1":
            raise DaemonClientError("Daemon connections require 127.0.0.1")
        self._drain_queue(self._interrupts)
        target_port = port or self._config.ipc.port
        tok_file = token_path or Path(self._config.ipc.token_path)
        if not tok_file.exists():
            raise DaemonClientError(f"Runtime token file missing: {tok_file}")
        token = tok_file.read_text(encoding="utf-8").strip()

        reader, writer = await asyncio.open_connection(target_host, target_port)
        self._reader = reader
        self._writer = writer

        try:
            hello = AuthHelloMsg(payload=AuthHello(protocol_version=PROTOCOL_VERSION, token=token))
            writer.write(encode_framed(hello))
            await writer.drain()

            ack_msg = await self._read_one(reader)
            if not isinstance(ack_msg, AuthAckMsg):
                raise DaemonClientError(f"Expected AuthAck, received {type(ack_msg).__name__}")
            if not ack_msg.payload.accepted:
                raise DaemonClientError(f"Auth rejected: {ack_msg.payload.error}")
        except Exception:
            await self.close()
            raise

        self._auth_ack = ack_msg.payload
        self._rx_task = asyncio.create_task(self._recv_loop(reader))
        return ack_msg.payload

    async def close(self) -> None:
        """Close the IPC connection cleanly."""
        if self._rx_task is not None:
            self._rx_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._rx_task
            self._rx_task = None
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
            self._writer = None
        self._reader = None

    async def _read_one(self, reader: asyncio.StreamReader) -> WireMessage:
        hdr = await reader.readexactly(4)
        (length,) = struct.unpack(">I", hdr)
        if length == 0 or length > MAX_WIRE_FRAME_BYTES:
            raise ProtocolError(f"Invalid incoming frame length: {length}")
        body = await reader.readexactly(length)
        return decode_body(body)

    async def _put_evict_oldest[T](self, q: asyncio.Queue[T], item: T) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        await q.put(item)

    async def _recv_loop(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                msg = await self._read_one(reader)
                if isinstance(msg, FramePacketMsg):
                    await self._put_evict_oldest(self._frames, msg.payload)
                elif isinstance(msg, UiaTreeSnapshotMsg):
                    reply = self._pending_uia.pop(msg.payload.request_id, None)
                    if reply is not None and not reply.done():
                        reply.set_result(msg.payload)
                elif isinstance(msg, WindowListSnapshotMsg):
                    await self._put_evict_oldest(self._windows, msg.payload.windows)
                elif isinstance(msg, OcrSnapshotMsg):
                    await self._put_evict_oldest(self._ocr, msg.payload)
                elif isinstance(msg, OcrRegionSnapshotMsg):
                    of = self._pending_ocr_region.pop(msg.payload.request_id, None)
                    if of is not None and not of.done():
                        of.set_result(msg.payload)
                elif isinstance(msg, SafetyInterruptMsg):
                    self._interrupts.put_nowait(msg.payload)
                elif isinstance(msg, PongMsg):
                    await self._put_evict_oldest(self._pongs, msg.payload.timestamp_ms)
                elif isinstance(msg, InputResultMsg):
                    fut = self._pending_input.pop(msg.payload.request_id, None)
                    if fut is not None and not fut.done():
                        fut.set_result((msg.payload.ok, msg.payload.error))
                elif isinstance(msg, WindowActionResultMsg):
                    wf = self._pending_win.pop(msg.payload.request_id, None)
                    if wf is not None and not wf.done():
                        wf.set_result((msg.payload.ok, msg.payload.matched_window, msg.payload.error))
                elif isinstance(msg, ElementAtPointMsg):
                    ef = self._pending_element.pop(msg.payload.request_id, None)
                    if ef is not None and not ef.done():
                        ef.set_result((msg.payload.node, msg.payload.top_window_hwnd))
        except (asyncio.IncompleteReadError, ProtocolError, ConnectionError):
            return
        finally:
            self._drain_queue(self._interrupts)
            self._interrupts.put_nowait(None)
            if self._writer is not None:
                self._writer.close()
            for reply in self._pending_uia.values():
                if not reply.done():
                    reply.set_exception(DaemonClientError("Daemon IPC disconnected"))
            self._pending_uia.clear()
            for fut in self._pending_input.values():
                if not fut.done():
                    fut.set_exception(DaemonClientError("Daemon IPC disconnected"))
            self._pending_input.clear()
            for wf in self._pending_win.values():
                if not wf.done():
                    wf.set_exception(DaemonClientError("Daemon IPC disconnected"))
            self._pending_win.clear()
            for ef in self._pending_element.values():
                if not ef.done():
                    ef.set_exception(DaemonClientError("Daemon IPC disconnected"))
            self._pending_element.clear()

    async def _send(self, msg: WireMessage) -> None:
        if self._writer is None or self._writer.is_closing():
            raise DaemonClientError("Not connected to skyfall-daemon")
        self._writer.write(encode_framed(msg))
        await self._writer.drain()

    @staticmethod
    def _drain_queue[T](q: asyncio.Queue[T]) -> None:
        while not q.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()

    async def ping(self, timeout_s: float = 2.0) -> float:
        """Send a Ping and return measured round-trip latency in milliseconds."""
        async with self._ping_lock:
            self._drain_queue(self._pongs)
            t0 = time.monotonic()
            ts_ms = time.monotonic_ns()
            await self._send(PingMsg(payload=PingPayload(timestamp_ms=ts_ms)))
            async with asyncio.timeout(timeout_s):
                while (await self._pongs.get()) != ts_ms:
                    continue
            return (time.monotonic() - t0) * 1000.0

    async def request_frame(self, timeout_s: float = 3.0) -> FramePacket:
        """Request an immediate screen capture frame."""
        async with self._frame_lock:
            self._drain_queue(self._frames)
            await self._send(RequestFrameMsg())
            return await asyncio.wait_for(self._frames.get(), timeout=timeout_s)

    async def request_frame_ex(
        self,
        *,
        max_width: int,
        include_cursor: bool,
        front_hwnd: int | None = None,
        timeout_s: float = 3.0,
    ) -> FramePacket:
        """Request a frame downscaled in Rust to `max_width` (0 = native), with/without cursor.

        Frame replies carry no request id, so this shares `request_frame`'s lock and queue:
        only one frame request is outstanding at a time and the next `FramePacket` answers it.
        """
        if max_width < 0:
            raise ValueError(f"max_width must be >= 0, got {max_width}")
        async with self._frame_lock:
            self._drain_queue(self._frames)
            await self._send(
                RequestFrameExMsg(
                    payload=RequestFrameExPayload(
                        max_width=max_width, include_cursor=include_cursor, front_hwnd=front_hwnd
                    )
                )
            )
            return await asyncio.wait_for(self._frames.get(), timeout=timeout_s)

    async def element_at_point(
        self,
        x_norm: float,
        y_norm: float,
        *,
        timeout_s: float = 1.5,
    ) -> tuple[UiaNode | None, int]:
        """Hit-test the UIA element at normalized `[0..1000]` virtual-desktop coordinates.

        Returns `(node, top_window_hwnd)`; `node` is None when nothing is accessible there and
        `top_window_hwnd` is the root owner of the top-level window under the point (0 if none).
        """
        req_id = self._next_req_id
        self._next_req_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[UiaNode | None, int]] = loop.create_future()
        self._pending_element[req_id] = fut
        try:
            await self._send(
                RequestElementAtPointMsg(
                    payload=RequestElementAtPointPayload(
                        request_id=req_id,
                        x_norm=max(0.0, min(1000.0, x_norm)),
                        y_norm=max(0.0, min(1000.0, y_norm)),
                    )
                )
            )
            return await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            self._pending_element.pop(req_id, None)

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        """Request a bounded Win32 UIAutomation snapshot (foreground, specific window, or all)."""
        req_id = self._next_req_id
        self._next_req_id += 1
        reply: asyncio.Future[UiaTreeSnapshot] = asyncio.get_running_loop().create_future()
        self._pending_uia[req_id] = reply
        try:
            await self._send(
                RequestUiaSnapshotMsg(
                    payload=RequestUiaSnapshotPayload(
                        request_id=req_id,
                        foreground_only=foreground_only,
                        target_hwnd=target_hwnd,
                        window_query=window_query,
                    )
                )
            )
            return await asyncio.wait_for(reply, timeout=timeout_s)
        finally:
            self._pending_uia.pop(req_id, None)

    async def list_windows(self, timeout_s: float = 3.0) -> list[WindowInfo]:
        """Enumerate all visible, uncloaked top-level Windows 11 windows."""
        async with self._win_lock:
            self._drain_queue(self._windows)
            await self._send(RequestWindowListMsg())
            return await asyncio.wait_for(self._windows.get(), timeout=timeout_s)

    async def request_ocr_snapshot(self, timeout_s: float = 3.0) -> OcrSnapshotPayload:
        """Run in-process Rust WinRT hardware OCR over the latest desktop frame."""
        async with self._ocr_lock:
            self._drain_queue(self._ocr)
            await self._send(RequestOcrSnapshotMsg())
            return await asyncio.wait_for(self._ocr.get(), timeout=timeout_s)

    async def request_ocr_region(self, region: RectPx, timeout_s: float = 1.0) -> OcrRegionSnapshotPayload:
        """OCR of one desktop rectangle only. Several can run at once (matched by request id)."""
        req_id = self._next_req_id
        self._next_req_id += 1
        fut: asyncio.Future[OcrRegionSnapshotPayload] = asyncio.get_running_loop().create_future()
        self._pending_ocr_region[req_id] = fut
        try:
            await self._send(
                RequestOcrRegionMsg(payload=RequestOcrRegionPayload(request_id=req_id, region=region))
            )
            return await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            self._pending_ocr_region.pop(req_id, None)

    async def manage_window(
        self,
        operation: WindowOperation,
        *,
        target_hwnd: int | None = None,
        query: str | None = None,
        timeout_s: float = 4.0,
    ) -> tuple[bool, WindowInfo | None, str | None]:
        """Focus, restore, minimize, maximize, snap, or close any open desktop window."""
        req_id = self._next_req_id
        self._next_req_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[bool, WindowInfo | None, str | None]] = loop.create_future()
        self._pending_win[req_id] = fut
        try:
            await self._send(
                ManageWindowMsg(
                    payload=ManageWindowPayload(
                        request_id=req_id,
                        target_hwnd=target_hwnd,
                        query=query,
                        operation=operation,
                    )
                )
            )
            return await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            self._pending_win.pop(req_id, None)

    async def send_overlay(self, command: OverlayCommand) -> None:
        """Dispatch an annotation or HUD status update to `skyfall-overlay`."""
        await self._send(OverlayCommandMsg(payload=command))

    async def set_takeover_watch(self, active: bool) -> None:
        """Watch physical mouse movement during a cancellable confirmation."""
        await self._send(SetTakeoverWatchMsg(payload=SetTakeoverWatchPayload(active=active)))
        if active:
            # The daemon processes messages in order. Confirm it reached this watch
            # before allowing a timed approval to start.
            await self.ping()

    async def resume_session(self) -> None:
        """Release a native takeover pause after the user explicitly re-arms."""
        await self._send(SafetyInterruptMsg(payload=ResumeSessionEvent()))

    async def set_action_speed(self, multiplier: float) -> None:
        """Set the daemon's global cursor-glide duration multiplier (fire-and-forget).

        `multiplier` is clamped to `0.4..2.0` (1.0 = default; larger = slower, more deliberate).
        """
        value = float(multiplier)
        if not math.isfinite(value):
            value = 1.0
        clamped = min(ACTION_SPEED_MULTIPLIER_MAX, max(ACTION_SPEED_MULTIPLIER_MIN, value))
        await self._send(SetActionSpeedMsg(payload=SetActionSpeedPayload(multiplier=clamped)))

    async def execute_input(
        self,
        action: InputAction,
        *,
        timeout_s: float = 5.0,
    ) -> tuple[bool, str | None]:
        """Dispatch a desktop `InputAction` and await completion status."""
        req_id = self._next_req_id
        self._next_req_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[bool, str | None]] = loop.create_future()
        self._pending_input[req_id] = fut
        try:
            await self._send(_build_execute_msg(req_id, action))
            return await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            self._pending_input.pop(req_id, None)

    def inject_interrupt(self, event: SafetyInterrupt) -> None:
        """Queue an interrupt raised locally (the SkyFall app's listen/pause button)."""
        self._interrupts.put_nowait(event)

    async def iter_interrupts(self) -> AsyncIterator[SafetyInterrupt]:
        """Yield hardware takeover / double-Escape / hotkey interrupts and panel UI events.

        Panel events (`PanelStopEvent`, `PanelTextSubmittedEvent`, `PanelClearMarksEvent`)
        arrive through the same `SafetyInterrupt` queue as the hook interrupts.
        """
        while True:
            event = await self._interrupts.get()
            if event is None:
                raise DaemonClientError("Daemon disconnected, safety interrupts unavailable")
            yield event


def _build_execute_msg(request_id: int, action: InputAction) -> WireMessage:
    from skyfall_brain.proto import ExecuteInputMsg, ExecuteInputPayload

    return ExecuteInputMsg(payload=ExecuteInputPayload(request_id=request_id, action=action))
