"""Per-user storage: preferences (plain JSON) and secrets (encrypted with Windows DPAPI).

Secrets (API secret, access token) are encrypted with the logged-in Windows
user's key, so the file is useless if copied to another account or machine.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_DIR_NAME = "IVSurfaceStudio"
DEFAULT_REDIRECT = "http://127.0.0.1:5055/callback"


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    path = Path(base) / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def delete_app_data(path: Path | None = None) -> bool:
    """Remove the whole app folder: settings, saved login, recorded IV history, caches and the log.

    Call only once nothing holds files open (worker stopped, log closed, lock released).
    Returns True if the folder is gone.
    """
    path = path or app_dir()
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


# ---------------------------------------------------------------- DPAPI ----

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _ENTROPY = b"IVSurfaceStudio/v1"

    def _blob(data: bytes) -> _Blob:
        buf = ctypes.create_string_buffer(data, len(data))
        blob = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob._buf = buf  # keep the buffer alive as long as the blob
        return blob

    def _call(fn, data: bytes) -> bytes:
        inp, ent, out = _blob(data), _blob(_ENTROPY), _Blob()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        if not fn(ctypes.byref(inp), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
            raise OSError("Windows could not encrypt/decrypt the stored credentials.")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)

    def protect(data: bytes) -> bytes:
        return _call(_crypt32.CryptProtectData, data)

    def unprotect(data: bytes) -> bytes:
        return _call(_crypt32.CryptUnprotectData, data)
else:  # pragma: no cover - development on other platforms only
    def protect(data: bytes) -> bytes:
        return data

    def unprotect(data: bytes) -> bytes:
        return data


class SecretStore:
    """Small encrypted key/value file in the app folder."""

    def __init__(self, path: Path | None = None):
        self.path = path or app_dir() / "secrets.bin"

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(unprotect(base64.b64decode(self.path.read_bytes())))
        except (OSError, ValueError):
            return {}

    def get(self, key: str, default=None):
        return self._load().get(key, default)

    def set(self, **values):
        data = self._load()
        for k, v in values.items():
            if v is None:
                data.pop(k, None)
            else:
                data[k] = v
        self.path.write_bytes(base64.b64encode(protect(json.dumps(data).encode())))

    def clear(self):
        if self.path.exists():
            self.path.unlink()


# ---------------------------------------------------------- preferences ----

DISCLAIMER_VERSION = 1


@dataclass
class Preferences:
    disclaimer_accepted: int = 0      # DISCLAIMER_VERSION the user last accepted
    broker: str = "upstox"            # upstox | kite: the account the app logs in to
    api_key: str = ""                 # Upstox API key
    kite_api_key: str = ""
    redirect_uri: str = DEFAULT_REDIRECT
    last_underlying: str = "NIFTY"
    max_expiries: int = 6
    rate: float = 0.065
    price_source: str = "auto"
    wing_sd: float = 3.5
    x_axis: str = "moneyness"         # moneyness | strike | logm
    refresh_ms: int = 1000
    hide_account_name: bool = False   # e.g. for screenshots and screen sharing
    window_geometry: str = ""
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None = None) -> "Preferences":
        path = path or app_dir() / "settings.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in known})

    def save(self, path: Path | None = None):
        path = path or app_dir() / "settings.json"
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
