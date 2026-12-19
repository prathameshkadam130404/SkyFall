"""Install the on-device click model on any PC: `python -m skyfall_brain.model_setup`.

Downloads three pinned files into `<SkyFall>/.toolchain/models` and checks each against its
published SHA-256 before use:

* MAI-UI-2B (Apache 2.0) as GGUF, Q8_0, and its image reader (mmproj): 2.28 GB;
* llama.cpp's Windows Vulkan build (MIT), which runs on NVIDIA, AMD and Intel graphics: 31 MB.

Files already present with the right checksum are not downloaded again. A partial download is
kept as `.part` and replaced, never used. Nothing runs from the archive until its hash matches.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from skyfall_brain import paths

LLAMA_BUILD = "b13435"


@dataclass(frozen=True, slots=True)
class Pinned:
    url: str
    path: Path
    sha256: str
    size: int


def pinned_files(models_dir: Path | None = None) -> tuple[Pinned, ...]:
    root = models_dir or paths.MODELS
    hf = "https://huggingface.co/mradermacher/MAI-UI-2B-GGUF/resolve/main"
    zip_name = f"llama-{LLAMA_BUILD}-bin-win-vulkan-x64.zip"
    return (
        Pinned(
            f"{hf}/MAI-UI-2B.Q8_0.gguf",
            root / "mai-ui-2b" / "MAI-UI-2B.Q8_0.gguf",
            "957cdf72613d43fe3a4d38daca566ac54a019cb17535bc0ad39beda5f17b9e9e",
            1_834_427_872,
        ),
        Pinned(
            f"{hf}/MAI-UI-2B.mmproj-Q8_0.gguf",
            root / "mai-ui-2b" / "MAI-UI-2B.mmproj-Q8_0.gguf",
            "abeaacca571eeaf59ff193d3485025d0e532cd9c04501ef6779a685182fe561e",
            445_053_216,
        ),
        Pinned(
            f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_BUILD}/{zip_name}",
            root / "llama-cpp-dl" / zip_name,
            "3944d9c22ea564b768eff65086dd701686912b9d4c4f88306dff6fe9c35fffc4",
            30_929_806,
        ),
    )


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def is_installed(item: Pinned) -> bool:
    return (
        item.path.is_file() and item.path.stat().st_size == item.size and sha256_of(item.path) == item.sha256
    )


def download(item: Pinned) -> None:
    """Fetch `item` to a `.part` file, check its hash, then move it into place."""
    item.path.parent.mkdir(parents=True, exist_ok=True)
    part = item.path.with_name(item.path.name + ".part")
    req = urllib.request.Request(item.url, headers={"User-Agent": "SkyFall-model-setup"})
    done = 0
    with urllib.request.urlopen(req, timeout=60) as resp, part.open("wb") as out:
        while block := resp.read(1 << 20):
            out.write(block)
            done += len(block)
            print(f"\r  {item.path.name}: {done / 1e6:,.0f} / {item.size / 1e6:,.0f} MB", end="", flush=True)
    print()
    got = sha256_of(part)
    if got != item.sha256:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{item.path.name}: checksum mismatch ({got}), file discarded")
    part.replace(item.path)


def extract_server(archive: Path, target: Path) -> Path:
    """Unpack llama.cpp into `target` (refusing any entry that would land outside it)."""
    target.mkdir(parents=True, exist_ok=True)
    root = target.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            dest = (target / member.filename).resolve()
            if not dest.is_relative_to(root):
                raise RuntimeError(f"unsafe path in archive: {member.filename}")
        zf.extractall(target)
    server = next(iter(sorted(target.rglob("llama-server.exe"))), None)
    if server is None:
        raise RuntimeError("llama-server.exe not found in the archive")
    return server


def install(models_dir: Path | None = None) -> int:
    root = models_dir or paths.MODELS
    items = pinned_files(root)
    missing = [i for i in items if not is_installed(i)]
    total = sum(i.size for i in missing)
    if missing:
        print(f"Downloading {len(missing)} file(s), {total / 1e9:.2f} GB, into {root}")
    for item in missing:
        download(item)
    archive = items[-1].path
    server_dir = root / "llama-cpp"
    if not (server_dir.is_dir() and any(server_dir.rglob("llama-server.exe"))):
        if server_dir.is_dir():
            shutil.rmtree(server_dir)
        extract_server(archive, server_dir)
    print(f"On-device click model ready in {root}. Restart SkyFall to use it.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="Only report what is installed")
    args = parser.parse_args(argv)
    if args.check:
        for item in pinned_files():
            print(f"{'ok     ' if is_installed(item) else 'missing'} {item.path}")
        return 0
    try:
        return install()
    except (OSError, RuntimeError) as exc:
        print(f"Model setup failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
