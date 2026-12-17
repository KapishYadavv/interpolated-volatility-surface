"""Locate bundled files both from source and inside the PyInstaller executable."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def resource(name: str) -> Path:
    return ROOT / name


def read_text(name: str, fallback: str = "") -> str:
    try:
        return resource(name).read_text(encoding="utf-8")
    except OSError:
        return fallback
