"""Inside-Blender authenticated localhost RPC server (127.0.0.1:9488) on main UI thread.

Zero files inside D:\\Blender are modified: loaded via `--python` on launch or `runpy.run_path`
into an already-open Blender instance. Exposes `SkyFallBlenderRpcServer` cleanly for tests too.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import math
import os
import queue
import socket
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_BLENDER_PORT = 9488


def _skyfall_root() -> Path:
    """The SkyFall folder. This file also runs inside Blender's own Python, where the
    `skyfall_brain` package cannot be imported, so it is worked out here the same way."""
    env = os.environ.get("SKYFALL_HOME", "").strip()
    return Path(env) if env else Path(__file__).resolve().parents[3]


SKYFALL_ROOT = _skyfall_root()
DEFAULT_TOKEN_PATH = SKYFALL_ROOT / "ops" / "runtime_token"
SNAPSHOT_DIR = SKYFALL_ROOT / ".toolchain" / "tmp"


@dataclass
class _QueuedRpc:
    request: dict[str, Any]
    done: threading.Event
    response: dict[str, Any] | None = None


def _load_expected_token(token_path: Path) -> str:
    if not token_path.exists():
        return ""
    return token_path.read_text(encoding="utf-8").strip()


class SkyFallBlenderRpcServer:
    """Thread-safe authenticated JSON-line TCP bridge delegating execution to a queue/callback."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = DEFAULT_BLENDER_PORT,
        token_path: Path = DEFAULT_TOKEN_PATH,
        inline_executor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError("Blender RPC requires 127.0.0.1")
        self.host = host
        self.token_path = token_path
        self._inline_executor = inline_executor
        self._queue: queue.Queue[_QueuedRpc] = queue.Queue(maxsize=32)
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # Exclusive: on Windows SO_REUSEADDR would let a second program bind the same port and
        # take its connections, so a request could reach a different Blender window.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self._srv.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        try:
            self._srv.bind((host, port))
        except OSError:
            self._srv.close()
            raise
        self.port = int(self._srv.getsockname()[1])
        self._srv.listen(8)
        self._srv.settimeout(0.25)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._accept_loop, name="skyfall-blender-rpc", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self._srv.close()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def pump_once(self, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Execute all queued requests on the caller's UI thread (called by `bpy.app.timers`)."""
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            try:
                item.response = handler(item.request)
            except Exception as exc:  # pragma: no cover - defensive runtime isolation
                item.response = {"ok": False, "error": str(exc), "traceback": traceback.format_exc()}
            finally:
                item.done.set()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_client, args=(conn,), name="skyfall-blender-conn", daemon=True
            ).start()

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(12.0)
            try:
                raw = bytearray()
                while len(raw) < 1_048_576:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw.extend(chunk)
                    if b"\n" in chunk:
                        break
                line = bytes(raw).splitlines()[0].decode("utf-8", errors="replace").strip()
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError("Request must be a JSON object")
            except Exception as exc:
                self._send_json(conn, {"ok": False, "error": f"Malformed RPC request: {exc}"})
                return

            expected = _load_expected_token(self.token_path)
            supplied = str(req.get("token", ""))
            if not expected or not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
                self._send_json(conn, {"ok": False, "error": "Unauthorized Blender RPC token"})
                return

            if self._inline_executor is not None:
                try:
                    resp = self._inline_executor(req)
                except Exception as exc:
                    resp = {"ok": False, "error": str(exc), "traceback": traceback.format_exc()}
                self._send_json(conn, resp)
                return

            job = _QueuedRpc(request=req, done=threading.Event())
            try:
                self._queue.put(job, timeout=1.0)
            except queue.Full:
                self._send_json(conn, {"ok": False, "error": "Blender RPC queue full"})
                return
            if not job.done.wait(timeout=20.0):
                self._send_json(conn, {"ok": False, "error": "Timed out awaiting Blender UI thread"})
                return
            self._send_json(conn, job.response or {"ok": False, "error": "Empty Blender reply"})

    @staticmethod
    def _send_json(conn: socket.socket, payload: dict[str, Any]) -> None:
        encoded = (json.dumps(payload) + "\n").encode("utf-8")
        try:
            conn.sendall(encoded)
        except OSError:
            return


NAMESPACE_KEY = "_skyfall_step_namespace"


def _plain(value: Any) -> Any:
    """A step's `result` as JSON-safe data (Blender objects become their names)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple, set)):
        return [_plain(v) for v in list(value)[:50]]
    return str(getattr(value, "name", value))[:200]


def _run_blender_command(req: dict[str, Any]) -> dict[str, Any]:
    """Execute inside Blender's main UI thread with full `bpy` & `bmesh` access."""
    import bmesh  # type: ignore[import-not-found]
    import bpy  # type: ignore[import-not-found]
    import mathutils  # type: ignore[import-not-found]
    from bpy_extras import view3d_utils  # type: ignore[import-not-found]

    def _inspect_scene() -> dict[str, Any]:
        objects: list[dict[str, Any]] = []
        area_box: dict[str, int] | None = None
        region_3d: Any = None
        region_area: Any = None

        win = bpy.context.window
        if win is not None:
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    region_area = area
                    for reg in area.regions:
                        if reg.type == "WINDOW":
                            region_3d = reg
                            area_box = {
                                "x": int(win.x + reg.x),
                                "y": int(win.y + reg.y),
                                "w": int(reg.width),
                                "h": int(reg.height),
                            }
                            break
                    break

        rv3d = region_area.spaces.active.region_3d if region_area is not None else None
        for obj in list(bpy.data.objects)[:60]:
            proj_px: list[int] | None = None
            if region_3d is not None and rv3d is not None and win is not None:
                vec2 = view3d_utils.location_3d_to_region_2d(region_3d, rv3d, obj.matrix_world.translation)
                if vec2 is not None:
                    proj_px = [
                        int(win.x + region_3d.x + vec2.x),
                        int(win.y + region_3d.y + region_3d.height - vec2.y),
                    ]
            objects.append(
                {
                    "name": obj.name,
                    "type": obj.type,
                    "location": [round(float(v), 3) for v in obj.location],
                    "dimensions": [round(float(v), 3) for v in obj.dimensions],
                    "screen_px": proj_px,
                }
            )
        return {
            "blender_version": list(bpy.app.version),
            "mode": str(getattr(bpy.context, "mode", "OBJECT")),
            "viewport_rect_px": area_box,
            "objects": objects,
        }

    def _snapshot(path: str, size: int) -> dict[str, Any]:
        """Render a quick solid-shaded picture of every visible object, from a temporary camera
        that frames them all. Works when Blender is behind other windows or without a window."""
        scene = bpy.context.scene
        meshes = [o for o in scene.objects if o.type in {"MESH", "CURVE", "SURFACE", "META", "FONT"}]
        meshes = [o for o in meshes if o.visible_get()]
        if not meshes:
            return {"ok": False, "error": "Nothing visible to picture"}
        corners = [o.matrix_world @ mathutils.Vector(c) for o in meshes for c in o.bound_box]
        lo = mathutils.Vector(
            (min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners))
        )
        hi = mathutils.Vector(
            (max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners))
        )
        centre = (lo + hi) / 2
        radius = max((hi - lo).length / 2, 0.5)
        cam_data = bpy.data.cameras.new("_skyfall_snapshot")
        cam_data.lens = 35
        cam = bpy.data.objects.new("_skyfall_snapshot", cam_data)
        scene.collection.objects.link(cam)
        direction = mathutils.Vector((1.0, -1.15, 0.75)).normalized()
        cam.location = centre + direction * radius * 3.2
        cam.rotation_euler = (centre - cam.location).to_track_quat("-Z", "Y").to_euler()
        render = scene.render
        saved = (
            scene.camera,
            render.engine,
            render.resolution_x,
            render.resolution_y,
            render.resolution_percentage,
            render.filepath,
            render.image_settings.file_format,
            scene.display.shading.color_type,
        )
        try:
            scene.camera = cam
            render.engine = "BLENDER_WORKBENCH"
            render.resolution_x = size
            render.resolution_y = round(size * 0.75)
            render.resolution_percentage = 100
            render.image_settings.file_format = "JPEG"
            scene.display.shading.color_type = "MATERIAL"
            render.filepath = path
            bpy.ops.render.render(write_still=True)
        finally:
            (
                scene.camera,
                render.engine,
                render.resolution_x,
                render.resolution_y,
                render.resolution_percentage,
                render.filepath,
                render.image_settings.file_format,
                scene.display.shading.color_type,
            ) = saved
            bpy.data.objects.remove(cam, do_unlink=True)
            bpy.data.cameras.remove(cam_data)
        return {"ok": True, "path": path}

    def _scene_fingerprint() -> int:
        """A digest of what a step can change: objects, their placement, mesh shape (read from
        the edit mesh in Edit Mode, where object data lags behind), modifiers, materials and the
        common scene settings. Equal before and after = the step changed nothing."""
        scene = bpy.context.scene
        parts: list[Any] = [
            scene.render.engine,
            scene.frame_current,
            len(bpy.data.materials),
            len(bpy.data.node_groups),
            bpy.context.mode,
        ]
        for ob in sorted(bpy.data.objects, key=lambda o: o.name):
            item: list[Any] = [ob.name, ob.type, ob.hide_viewport, ob.parent.name if ob.parent else ""]
            item.extend(round(v, 4) for row in ob.matrix_world for v in row)
            item.append(tuple(m.type for m in ob.modifiers))
            item.append(tuple(slot.material.name if slot.material else "" for slot in ob.material_slots))
            if ob.type == "MESH" and ob.data is not None:
                if ob.mode == "EDIT":
                    bm = bmesh.from_edit_mesh(ob.data)
                    coords = [v.co for v in bm.verts]
                    item.extend((len(coords), len(bm.faces)))
                else:
                    coords = [v.co for v in ob.data.vertices]
                    item.extend((len(coords), len(ob.data.polygons)))
                item.append(round(sum(c.x + 2.0 * c.y + 3.0 * c.z for c in coords), 4))
            parts.append(tuple(item))
        return hash(tuple(parts))

    op = str(req.get("op", "inspect_scene"))
    if op == "inspect_scene":
        return {"ok": True, "scene": _inspect_scene()}
    if op == "snapshot":
        target = str(req.get("path") or "")
        try:
            inside = Path(target).resolve().is_relative_to(SNAPSHOT_DIR.resolve())
        except (OSError, ValueError):
            inside = False
        if not target.lower().endswith((".jpg", ".jpeg")) or not inside:
            return {"ok": False, "error": f"Snapshots are written only under {SNAPSHOT_DIR}"}
        return _snapshot(target, max(160, min(1024, int(req.get("size", 640)))))
    if op == "exec_python":
        code = str(req.get("code", ""))
        # One namespace per session, so a step can use names an earlier step defined.
        # `fresh` (sent with a session's first step) starts a new one.
        registry: dict[str, Any] = bpy.app.driver_namespace
        ns = registry.get(NAMESPACE_KEY)
        if req.get("fresh") or not isinstance(ns, dict):
            ns = {}
            registry[NAMESPACE_KEY] = ns
        ns.update({"bpy": bpy, "bmesh": bmesh, "math": math, "mathutils": mathutils, "result": None})
        # A failing step is undone: whatever it created is removed, so its repair starts clean
        # instead of adding duplicates next to half-made objects.
        collections = ("objects", "meshes", "materials", "curves", "cameras", "lights")
        before = {name: set(getattr(bpy.data, name).keys()) for name in collections}
        print_before = _scene_fingerprint()
        try:
            exec(compile(code, "<skyfall_blender_live>", "exec"), ns, ns)
        except Exception as exc:
            removed: list[str] = []
            for name in collections:
                data = getattr(bpy.data, name)
                for key in set(data.keys()) - before[name]:
                    block = data.get(key)
                    if block is not None:
                        with contextlib.suppress(Exception):
                            data.remove(block)
                            removed.append(key)
            return {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc()[-1500:],
                "rolled_back": removed[:40],
            }
        if bpy.context.window is not None:
            for area in bpy.context.window.screen.areas:
                area.tag_redraw()
        return {
            "ok": True,
            "result": _plain(ns.get("result")),
            "scene": _inspect_scene(),
            "changed": _scene_fingerprint() != print_before,
        }
    return {"ok": False, "error": f"Unknown Blender RPC op '{op}'"}


SERVER_KEY = "_skyfall_bridge_server"
"""Where the running server is kept: `bpy.app.driver_namespace`, a plain dict that lives as
long as the Blender process. (`bpy.app` itself takes no new attributes.)"""


BRIDGE_PORTS = range(DEFAULT_BLENDER_PORT, DEFAULT_BLENDER_PORT + 10)
"""Each open Blender takes the first free port here, so several windows each get their own."""
BRIDGE_REGISTRY = SKYFALL_ROOT / "ops" / "bridges"
"""`blender-<pid>.json` = {"pid", "port"}: which port belongs to which Blender process."""


def registry_file(pid: int, key: str = "blender") -> Path:
    return BRIDGE_REGISTRY / f"{key}-{pid}.json"


def registered_port(pid: int, key: str = "blender") -> int | None:
    """The bridge port of the app process `pid`, if that process registered one."""
    try:
        data = json.loads(registry_file(pid, key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    port = data.get("port") if isinstance(data, dict) else None
    return int(port) if isinstance(port, int) and data.get("pid") == pid else None


def _bind_first_free(token_path: Path) -> SkyFallBlenderRpcServer:
    last: OSError | None = None
    for port in BRIDGE_PORTS:
        try:
            return SkyFallBlenderRpcServer(port=port, token_path=token_path)
        except OSError as exc:
            last = exc
    raise last or OSError("No free SkyFall bridge port")


def bootstrap_in_blender() -> None:
    """Register the idempotent RPC server inside the live Blender process."""
    import atexit
    import os

    import bpy

    registry: dict[str, Any] = bpy.app.driver_namespace
    if registry.get(SERVER_KEY) is not None:
        return
    server = _bind_first_free(DEFAULT_TOKEN_PATH)
    marker = registry_file(os.getpid())
    with contextlib.suppress(OSError):
        BRIDGE_REGISTRY.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"pid": os.getpid(), "port": server.port}), encoding="utf-8")
        atexit.register(lambda: marker.unlink(missing_ok=True))

    def _timer_pump() -> float:
        server.pump_once(_run_blender_command)
        return 0.02

    # The pump is registered before the socket accepts anything, so no request can wait on a
    # queue that nobody drains.
    bpy.app.timers.register(_timer_pump, persistent=True)
    registry[SERVER_KEY] = server
    server.start()


if __name__ == "__main__":
    bootstrap_in_blender()


STARTUP_MODULE_NAME = "skyfall_bridge.py"
_BRIDGE_SOURCE = Path(__file__).resolve()


def startup_module_source(bridge_path: Path = _BRIDGE_SOURCE) -> str:
    """Blender startup module that starts the SkyFall bridge whenever Blender opens.

    It only listens on 127.0.0.1 and every request must carry SkyFall's runtime token.
    """
    return (
        '"""SkyFall bridge (installed by SkyFall). Starts the token-protected local RPC server."""\n'
        "import runpy\n\n"
        "import bpy\n\n"
        f"_BRIDGE = r'{bridge_path.as_posix()}'\n\n\n"
        "def _start():\n"
        "    try:\n"
        "        runpy.run_path(_BRIDGE, run_name='__main__')\n"
        "    except Exception as exc:  # Bridge missing or port busy: Blender still works.\n"
        "        print('SkyFall bridge not started:', exc)\n"
        "    return None\n\n\n"
        "def register():\n"
        "    bpy.app.timers.register(_start, first_interval=1.0, persistent=True)\n\n\n"
        "def unregister():\n"
        f"    server = bpy.app.driver_namespace.pop('{SERVER_KEY}', None)\n"
        "    if server is not None:\n"
        "        server.stop()\n"
    )


def blender_startup_dir(blender_exe: Path) -> Path | None:
    """`<install>/<version>/scripts/startup` next to `blender.exe`, if present."""
    for candidate in sorted(blender_exe.parent.glob("*/scripts/startup")):
        if candidate.is_dir():
            return candidate
    return None


def user_startup_dir(blender_exe: Path) -> Path | None:
    """`%APPDATA%/Blender Foundation/Blender/<version>/scripts/startup` for this Blender: always
    writable, unlike an install under Program Files."""
    appdata = os.environ.get("APPDATA", "").strip()
    versions = (
        sorted(
            (d.name for d in blender_exe.parent.iterdir() if d.is_dir() and d.name[:1].isdigit()),
            reverse=True,
        )
        if blender_exe.parent.is_dir()
        else []
    )
    if not appdata or not versions:
        return None
    return Path(appdata) / "Blender Foundation" / "Blender" / versions[0] / "scripts" / "startup"


def install_startup_bridge(blender_exe: Path, bridge_path: Path = _BRIDGE_SOURCE) -> Path | None:
    """Install (or refresh) the startup module once. Returns its path, or None if impossible.

    The install's own startup folder is tried first; when it is not writable (Program Files),
    the user's Blender folder is used instead."""
    source = startup_module_source(bridge_path)
    for startup in (blender_startup_dir(blender_exe), user_startup_dir(blender_exe)):
        if startup is None:
            continue
        target = startup / STARTUP_MODULE_NAME
        try:
            startup.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.read_text(encoding="utf-8") != source:
                target.write_text(source, encoding="utf-8")
        except OSError:
            continue
        return target
    return None
