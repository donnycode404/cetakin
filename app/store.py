"""State aplikasi (satu file JSON) + siaran perubahan ke semua browser/HP lewat SSE."""
import asyncio
import json
import os
import secrets
import threading
import time

from . import config

LOCK = threading.RLock()
PATH = config.ROOT / "state.json"
CODE_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"

DD = {"color": "gray", "quality": "std", "margin": "normal"}
RD = {"dens": 60, "gap": 3}
FD = {"ptype": "glossy", "quality": "high"}


def _t(i, n, w, h, on, d):
    return {"id": i, "name": n, "w": w, "h": h, "on": on, "def": dict(d)}


DEFAULT = {
    "folders": ["Inbox", "Resi", "Dokumen", "Foto", "Hasil scan"],
    "files": [], "shares": [], "printers": [], "usbNew": [], "ignored": [],
    "queue": [], "hist": [], "paused": False,
    "tpls": {
        "doc": [_t("A4", "A4", 210, 297, 1, DD), _t("F4", "F4 (Folio)", 215, 330, 1, DD), _t("A5", "A5", 148, 210, 0, DD),
                _t("B5", "B5", 176, 250, 0, DD), _t("Letter", "Letter", 216, 279, 0, DD), _t("Legal", "Legal", 216, 356, 0, DD)],
        "resi": [_t("100x150", "Label 100×150", 100, 150, 1, RD), _t("78x100", "Label 78×100", 78, 100, 1, RD),
                 _t("100x100", "Label 100×100", 100, 100, 0, RD), _t("58x40", "Label 58×40", 58, 40, 0, RD)],
        "foto": [_t("A4", "A4", 210, 297, 1, FD), _t("A5", "A5", 148, 210, 0, FD), _t("4R", "4R (10×15 cm)", 102, 152, 1, FD),
                 _t("5R", "5R (13×18 cm)", 127, 178, 0, FD), _t("Letter", "Letter", 216, 279, 0, FD)],
    },
    "jt": [
        {"id": "none", "name": "Tanpa jeda", "desc": "Cetak terus tanpa istirahat.", "every": 0, "dur": 0, "unit": "m"},
        {"id": "thermal", "name": "Hemat head thermal", "desc": "Cetak resi banyak supaya printer label tidak panas.", "every": 50, "dur": 1, "unit": "m"},
        {"id": "long", "name": "Dokumen panjang", "desc": "Dokumen tebal di printer biasa.", "every": 20, "dur": 2, "unit": "m"},
        {"id": "photo", "name": "Cetak foto", "desc": "Memberi waktu tinta foto mengering.", "every": 5, "dur": 3, "unit": "m"},
    ],
    "qr": {"code": "", "exp": 0},
    "acct": {},
    "sessions": {},
}
PUBLIC = ["files", "folders", "shares", "printers", "usbNew", "queue", "hist", "paused", "tpls", "jt"]


def _load() -> dict:
    s = json.loads(json.dumps(DEFAULT))
    if PATH.exists():
        try:
            s.update(json.loads(PATH.read_text("utf-8")))
        except Exception as e:  # noqa: BLE001
            print("state.json rusak, memakai bawaan:", e, flush=True)
    return s


S = _load()
# job yang terputus saat container mati diulang dari awal halaman yang belum selesai
for _j in S["queue"]:
    if _j.get("status") == "printing":
        _j["status"] = "waiting"
    _j["cool"] = 0
# antrean CUPS ada di dalam container dan hilang saat restart: siapkan ulang
for _p in S["printers"]:
    _p["queue"] = None
    _p.pop("err", None)
_dirty = threading.Event()


def save_now():
    with LOCK:
        data = json.dumps(S, ensure_ascii=False)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(data, "utf-8")
    os.replace(tmp, PATH)


def save():
    _dirty.set()


def _saver():
    while True:
        _dirty.wait()
        time.sleep(0.5)
        _dirty.clear()
        try:
            save_now()
        except Exception as e:  # noqa: BLE001
            print("Gagal menyimpan state:", e, flush=True)


threading.Thread(target=_saver, daemon=True, name="saver").start()


def nid(prefix: str) -> str:
    return prefix + secrets.token_hex(5)


def new_code() -> str:
    used = {x.get("tok") for x in S["shares"]} | {S["qr"].get("code")}
    while True:
        c = "".join(secrets.choice(CODE_ALPHABET) for _ in range(config.SHARE_CODE_LENGTH))
        if c not in used:
            return c


# ---------- siaran SSE ----------
_listeners: set = set()
_loop: asyncio.AbstractEventLoop | None = None


def set_loop(loop):
    global _loop
    _loop = loop


def add_listener(q):
    _listeners.add(q)


def remove_listener(q):
    _listeners.discard(q)


def snapshot(keys=None) -> dict:
    with LOCK:
        out = {}
        for k in keys or PUBLIC:
            v = S[k]
            if k == "files":
                v = [f for f in v if not f.get("hidden")]
            if k == "printers":
                v = [{a: b for a, b in p.items() if not a.startswith("_")} for p in v]
            out[k] = json.dumps(v, ensure_ascii=False)
        return out


def _emit(msg: dict):
    if not _loop:
        return
    for q in list(_listeners):
        try:
            _loop.call_soon_threadsafe(q.put_nowait, msg)
        except Exception:  # noqa: BLE001
            pass


def publish(*keys):
    """Kirim key yang berubah ke semua klien dan tandai untuk disimpan."""
    save()
    _emit({"type": "data", "d": snapshot(keys or None)})


def toast(msg: str, kind: str = ""):
    _emit({"type": "toast", "m": msg, "k": kind})


def kick(ver: int):
    _emit({"type": "auth", "ver": ver})
