"""Images moving between apps.

An image is grabbed from wherever the user sees it (a region of the screen, the clipboard after
"Copy image", or the file a site's download button just saved), kept on a small shelf, and put
where the user wants it: on the clipboard (any app pastes it with Ctrl+V) or straight into a
creative app through its own scripting (Photoshop/Illustrator/InDesign place it, Blender adds a
reference image or a textured plane, After Effects and DaVinci Resolve import it).

Placement scripts are written here, not by a model: they only ever open the one image file
SkyFall saved or the user downloaded.
"""

from __future__ import annotations

import contextlib
import ctypes
import io
import json
import os
import re
import shutil
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageGrab

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")
PARTIAL_SUFFIXES = (".crdownload", ".part", ".tmp", ".download", ".opdownload", ".partial")
MIN_SIDE_PX = 16
SHELF_KEEP = 12
PLACE_MODES = ("auto", "layer", "new_document", "reference", "plane")
FOLDERID_DOWNLOADS = "{374DE290-123F-4565-9164-39C4925E467B}"
KNOWN_FOLDERS: dict[str, tuple[str, str]] = {
    "desktop": ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "Desktop"),
    "downloads": (FOLDERID_DOWNLOADS, "Downloads"),
    "pictures": ("{33E28130-4E1E-4676-835A-98395C3BC3BB}", "Pictures"),
    "documents": ("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "Documents"),
}
"""Folders a picture can be saved to by name (their real location, even when redirected)."""


@dataclass(frozen=True, slots=True)
class ShelfImage:
    path: Path
    source: str
    width: int
    height: int
    at: float

    def describe(self) -> dict[str, Any]:
        return {
            "image_path": str(self.path),
            "source": self.source,
            "size": f"{self.width}x{self.height}",
        }


class ImageShelf:
    """The images SkyFall grabbed or made this session, newest last."""

    def __init__(self, folder: Path, *, keep: int = SHELF_KEEP) -> None:
        self._folder = folder
        self._keep = max(1, keep)
        self._items: list[ShelfImage] = []
        self._serial = 0

    @property
    def latest(self) -> ShelfImage | None:
        return self._items[-1] if self._items else None

    def items(self) -> list[ShelfImage]:
        return list(self._items)

    def add_image(self, image: Image.Image, source: str) -> ShelfImage:
        """Save `image` as PNG in the shelf folder and remember it."""
        self._folder.mkdir(parents=True, exist_ok=True)
        self._serial += 1
        path = self._folder / f"{source}-{time.strftime('%Y%m%d-%H%M%S')}-{self._serial}.png"
        keep_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
        image.convert("RGBA" if keep_alpha else "RGB").save(path, format="PNG")
        return self._remember(ShelfImage(path, source, image.width, image.height, time.time()))

    def add_file(self, path: Path, source: str) -> ShelfImage:
        """Remember an image file where it is (a download, a generated file)."""
        with Image.open(path) as img:
            width, height = img.size
        return self._remember(ShelfImage(path, source, width, height, time.time()))

    def _remember(self, item: ShelfImage) -> ShelfImage:
        self._items = [i for i in self._items if i.path != item.path] + [item]
        self._items = self._items[-self._keep :]
        return item


def preview_jpeg(path: Path, *, max_side: int = 1024) -> bytes:
    """A JPEG of the image for a model to look at (transparent parts on white)."""
    with Image.open(path) as img:
        img.load()
        rgb = _flatten(img)
    rgb.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _flatten(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        out = Image.new("RGB", rgba.size, (255, 255, 255))
        out.paste(rgba, mask=rgba.getchannel("A"))
        return out
    return img.convert("RGB")


# --------------------------------------------------------------------------- grabbing


def crop_box(frame: bytes, box_2d: Any) -> Image.Image:
    """The part of a full-resolution desktop frame inside `box_2d` ([ymin, xmin, ymax, xmax],
    0-1000 of the frame). Raises ValueError for a box that is not a usable image region."""
    if not isinstance(box_2d, list | tuple) or len(box_2d) != 4:
        raise ValueError("box_2d must be [ymin, xmin, ymax, xmax] in 0-1000")
    try:
        ymin, xmin, ymax, xmax = (min(1000.0, max(0.0, float(v))) for v in box_2d)
    except (TypeError, ValueError) as exc:
        raise ValueError("box_2d must hold four numbers") from exc
    with Image.open(io.BytesIO(frame)) as img:
        img.load()
        w, h = img.size
        left, right = sorted((round(xmin / 1000 * w), round(xmax / 1000 * w)))
        top, bottom = sorted((round(ymin / 1000 * h), round(ymax / 1000 * h)))
        if right - left < MIN_SIDE_PX or bottom - top < MIN_SIDE_PX:
            raise ValueError("That box is too small to be an image; give the whole picture's box_2d")
        return img.convert("RGB").crop((left, top, right, bottom))


def read_clipboard_image() -> Image.Image | None:
    """The image on the clipboard ("Copy image" in a browser or app), or an image file copied
    in Explorer; None when the clipboard holds no image."""
    grabbed: Any = ImageGrab.grabclipboard()
    if isinstance(grabbed, Image.Image):
        grabbed.load()
        return grabbed
    if isinstance(grabbed, list):
        for name in grabbed:
            path = Path(str(name))
            if path.suffix.casefold() in IMAGE_SUFFIXES and path.is_file():
                with Image.open(path) as img:
                    img.load()
                    return img.copy()
    return None


def downloads_folder() -> Path:
    """The user's Downloads folder (wherever they moved it)."""
    return known_folder("downloads")


def known_folder(key: str) -> Path:
    """The user's Desktop, Downloads, Pictures or Documents folder (wherever they moved it)."""
    folder_id, fallback = KNOWN_FOLDERS[key]
    if sys.platform == "win32":
        found = _known_folder(folder_id)
        if found is not None:
            return found
    return Path.home() / fallback


def folder_key(name: str) -> str | None:
    """'my desktop', 'Desktop folder' -> 'desktop'; None for anything else."""
    words = set(re.findall(r"[a-z]+", name.casefold()))
    for key in KNOWN_FOLDERS:
        if key in words or key.rstrip("s") in words:
            return key
    return None


def save_to_folder(src: Path, folder: Path, name: str = "") -> Path:
    """Copy the picture into `folder` under a clean, unused file name; returns the new path."""
    raw = name.strip()
    if raw.casefold().endswith(src.suffix.casefold()):
        raw = raw[: -len(src.suffix)]
    stem = " ".join(re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", raw).split()).strip(" .")[:80] or src.stem
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}{src.suffix}"
    n = 2
    while target.exists():
        target = folder / f"{stem} ({n}){src.suffix}"
        n += 1
    shutil.copy2(src, target)
    return target


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_ubyte * 8),
    ]


def _known_folder(folder_id: str) -> Path | None:
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(_Guid),
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    guid = _Guid.from_buffer_copy(uuid.UUID(folder_id).bytes_le)
    out = ctypes.c_wchar_p()
    if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
        return None
    try:
        return Path(out.value) if out.value else None
    finally:
        # The shell allocated the string; it must be released with CoTaskMemFree.
        ole32.CoTaskMemFree(ctypes.cast(out, ctypes.c_void_p))


def newest_download(since: float, folder: Path | None = None) -> Path | None:
    """The newest finished image in Downloads saved at or after `since` (epoch seconds)."""
    root = folder or downloads_folder()
    best: tuple[float, Path] | None = None
    with contextlib.suppress(OSError):
        for entry in os.scandir(root):
            name = entry.name.casefold()
            if not entry.is_file() or name.endswith(PARTIAL_SUFFIXES):
                continue
            if not name.endswith(IMAGE_SUFFIXES):
                continue
            stamp = max(entry.stat().st_mtime, entry.stat().st_ctime)
            if stamp >= since - 2.0 and (best is None or stamp > best[0]):
                best = (stamp, Path(entry.path))
    return best[1] if best else None


# --------------------------------------------------------------------------- clipboard (write)

CF_DIB = 8
GMEM_MOVEABLE = 0x0002


def clipboard_payloads(image: Image.Image) -> list[tuple[str, bytes]]:
    """What goes on the clipboard: a device-independent bitmap every Windows app pastes, and
    PNG bytes for the apps that keep transparency (registered format "PNG")."""
    bmp = io.BytesIO()
    _flatten(image).save(bmp, format="BMP")
    png = io.BytesIO()
    image.save(png, format="PNG")
    # A CF_DIB is a .bmp file without its 14-byte file header.
    return [("CF_DIB", bmp.getvalue()[14:]), ("PNG", png.getvalue())]


@contextlib.contextmanager
def _open_clipboard(user32: Any) -> Iterator[None]:
    for _ in range(20):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)  # another program holds it for a moment
    else:
        raise OSError("The clipboard is busy")
    try:
        yield
    finally:
        user32.CloseClipboard()


def write_clipboard_image(image: Image.Image) -> None:
    """Put `image` on the Windows clipboard (replacing what is there)."""
    if sys.platform != "win32":
        raise OSError("The clipboard is only written on Windows")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.CloseClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
    user32.RegisterClipboardFormatW.restype = ctypes.c_uint
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    payloads = clipboard_payloads(image)
    with _open_clipboard(user32):
        if not user32.EmptyClipboard():
            raise OSError("Could not clear the clipboard")
        for name, data in payloads:
            fmt = CF_DIB if name == "CF_DIB" else user32.RegisterClipboardFormatW(name)
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not handle:
                raise OSError("Out of memory for the clipboard")
            locked = kernel32.GlobalLock(handle)
            if not locked:
                kernel32.GlobalFree(handle)
                raise OSError("Could not lock clipboard memory")
            try:
                ctypes.memmove(locked, data, len(data))
            finally:
                kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(fmt, handle):
                # Ownership passes to the system only when SetClipboardData succeeds.
                kernel32.GlobalFree(handle)
                raise OSError(f"Could not put the image on the clipboard ({name})")


# --------------------------------------------------------------------------- placing by script


def place_script(surface_key: str, path: Path, *, mode: str = "auto", name: str = "") -> str | None:
    """Script that brings the image file into the app, or None when the app has no such route
    (then the clipboard and Ctrl+V are used)."""
    file_js = json.dumps(path.resolve().as_posix())
    label = (name or path.stem)[:60]
    if surface_key == "photoshop":
        open_doc = (
            "app.open(f);r='Opened as a new document: '+app.activeDocument.name+' ('+"
            "app.activeDocument.width+' x '+app.activeDocument.height+')';"
        )
        place = (
            "var d=new ActionDescriptor();d.putPath(charIDToTypeID('null'),f);"
            "d.putEnumerated(charIDToTypeID('FTcs'),charIDToTypeID('QCSt'),charIDToTypeID('Qcsa'));"
            "executeAction(stringIDToTypeID('placeEvent'),d,DialogModes.NO);"
            f"try{{app.activeDocument.activeLayer.name={json.dumps(label)};}}catch(e2){{}}"
            "r='Placed as layer \\''+app.activeDocument.activeLayer.name+'\\' in '+app.activeDocument.name;"
        )
        if mode == "new_document":
            body = open_doc
        else:
            body = f"if(app.documents.length==0){{{open_doc}}}else{{{place}}}"
        return f"var f=new File({file_js});var r;{body}r;"
    if surface_key == "illustrator":
        return (
            f"var f=new File({file_js});var d=app.documents.length?app.activeDocument:app.documents.add();"
            "var p=d.placedItems.add();p.file=f;"
            f"p.name={json.dumps(label)};p.embed();'Placed in '+d.name;"
        )
    if surface_key == "indesign":
        return (
            f"var f=new File({file_js});var d=app.documents.length?app.activeDocument:app.documents.add();"
            "var pg=(app.layoutWindows.length&&app.activeWindow.activePage)?"
            "app.activeWindow.activePage:d.pages[0];"
            "pg.place(f);'Placed on page '+pg.name+' of '+d.name;"
        )
    if surface_key == "aftereffects":
        return (
            "app.beginUndoGroup('SkyFall: add image');"
            f"var it=app.project.importFile(new ImportOptions(new File({file_js})));"
            "var c=app.project.activeItem;var r;"
            "if(c&&(c instanceof CompItem)){c.layers.add(it);r='Added to the composition '+c.name;}"
            "else{r='Imported into the project as '+it.name;}"
            "app.endUndoGroup();r;"
        )
    if surface_key == "resolve":
        return (
            "pool = resolve.GetProjectManager().GetCurrentProject().GetMediaPool()\n"
            f"items = pool.ImportMedia([{path.resolve().as_posix()!r}])\n"
            "result = 'Imported into the media pool' if items else 'Resolve did not import the file'\n"
        )
    if surface_key == "blender":
        return _blender_place(path, "plane" if mode == "plane" else "reference", label)
    return None


def _blender_place(path: Path, mode: str, label: str) -> str:
    return f"""
import math
img = bpy.data.images.load({path.resolve().as_posix()!r}, check_existing=True)
w, h = (img.size[0] or 1), (img.size[1] or 1)
name = {label!r}
if {mode!r} == "plane":
    a = w / h
    me = bpy.data.meshes.new(name)
    me.from_pydata([(-a, 0, 0), (a, 0, 0), (a, 0, 2), (-a, 0, 2)], [], [(0, 1, 2, 3)])
    uv = me.uv_layers.new(name="UVMap")
    for loop, co in zip(me.loops, ((0, 0), (1, 0), (1, 1), (0, 1))):
        uv.data[loop.index].uv = co
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = img
    links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
    me.materials.append(mat)
    ob = bpy.data.objects.new(name, me)
    kind = "a picture plane"
else:
    ob = bpy.data.objects.new(name, None)
    ob.empty_display_type = "IMAGE"
    ob.data = img
    ob.empty_display_size = 4.0
    ob.empty_image_offset = (-0.5, 0.0)
    ob.rotation_euler = (math.radians(90), 0, 0)
    ob.location = (0, 4, 0)
    ob.use_empty_image_alpha = True
    ob.color[3] = 0.6
    kind = "a reference image behind the scene (front view)"
bpy.context.scene.collection.objects.link(ob)
result = "Added " + ob.name + " as " + kind + " (" + str(w) + "x" + str(h) + " px)"
"""
