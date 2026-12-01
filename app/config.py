"""Pengaturan dari environment variable (diisi lewat CasaOS / docker-compose)."""
import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


DATA = Path(os.getenv("DATA_DIR", "/data"))
ROOT = DATA / "v2"
FILES = ROOT / "files"
TMP = ROOT / "tmp"
DRIVERS = DATA / "drivers"

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
LOCAL_BASE_URL = os.getenv("LOCAL_BASE_URL", "").rstrip("/")
ADMIN_USER = os.getenv("ADMIN_USER", "admin").strip() or "admin"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
RESET_PASSWORD = os.getenv("RESET_PASSWORD", "0").lower() in ("1", "true", "yes")
MAX_UPLOAD_MB = max(1, _int("MAX_UPLOAD_MB", 25))
RETENTION_DAYS = max(0, _int("RETENTION_DAYS", 0))
SHARE_CODE_LENGTH = max(8, min(32, _int("SHARE_CODE_LENGTH", 10)))
USB_SCAN_INTERVAL = max(1.0, float(os.getenv("USB_SCAN_INTERVAL", "3") or 3))
SESSION_DAYS = max(1, _int("SESSION_DAYS", 30))
THERMAL_DPI = _int("THERMAL_DPI", 203)
DEMO = os.getenv("CETAKIN_DEMO", "").lower() in ("1", "true", "yes")  # tampilkan teks penjelasan (hanya untuk uji lokal)

for d in (ROOT, FILES, TMP):
    d.mkdir(parents=True, exist_ok=True)
