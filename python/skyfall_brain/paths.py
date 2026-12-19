"""Where SkyFall keeps its files, on any PC.

`ROOT` is the SkyFall folder: the `SKYFALL_HOME` environment variable when set, else the folder
this package is installed in (`<root>/python/skyfall_brain`). Nothing assumes a drive letter.
"""

from __future__ import annotations

import os
from pathlib import Path


def _root() -> Path:
    env = os.environ.get("SKYFALL_HOME", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


ROOT = _root()
OPS = ROOT / "ops"
CONFIG = ROOT / "config"
TMP = ROOT / ".toolchain" / "tmp"
MODELS = ROOT / ".toolchain" / "models"
OUTPUTS = ROOT / "outputs"
ENV_FILE = ROOT / ".env"
TOKEN_FILE = OPS / "runtime_token"


def under_root(path: str) -> str:
    """A path from the config: relative paths are inside the SkyFall folder."""
    p = Path(path)
    return str(p if p.is_absolute() else ROOT / p)
