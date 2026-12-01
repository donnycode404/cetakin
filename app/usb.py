"""Deteksi printer USB otomatis (port mana saja), antrean CUPS, kirim data ke printer label."""
import glob
import os
import re
import shutil
import subprocess
import threading
import time

from . import config, store

SYS = "/sys/bus/usb/devices"
THERMAL_HINT = re.compile(r"xprinter|xp-\d|label|tsc|zebra|godex|gprinter|pos|thermal|hprt|rongta|iware", re.I)


def _r(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def scan() -> list[dict]:
    """Semua perangkat USB yang punya antarmuka printer (class 07)."""
    if os.getenv("CETAKIN_FAKE_USB"):  # hanya untuk uji coba tanpa printer
        import json
        return json.loads(os.environ["CETAKIN_FAKE_USB"])
    out = []
    for dev in glob.glob(f"{SYS}/*"):
        base = os.path.basename(dev)
        if ":" in base or not os.path.exists(f"{dev}/idVendor"):
            continue
        classes = {_r(p) for p in glob.glob(f"{dev}/{base}:*/bInterfaceClass")}
        if "07" not in classes:
            continue
        vid, pid, serial = _r(f"{dev}/idVendor"), _r(f"{dev}/idProduct"), _r(f"{dev}/serial")
        man, prod = _r(f"{dev}/manufacturer"), _r(f"{dev}/product")
        name = prod if man and prod.lower().startswith(man.lower()) else f"{man} {prod}".strip()
        name = re.sub(r"\s+series$", "", name or f"Printer USB {vid}:{pid}", flags=re.I)
        kind = "thermal" if THERMAL_HINT.search(f"{man} {prod}") and vid != "04b8" else "inkjet"
        out.append({"key": f"{vid}:{pid}:{serial or base}", "vid": vid, "pid": pid, "serial": serial,
                    "name": name, "kind": kind, "scan": vid == "04b8" and "ff" in classes,
                    "bus": _r(f"{dev}/busnum"), "dev": _r(f"{dev}/devnum")})
    return out


UNSUPPORTED = re.compile(r"receipt|tm-t|tm-u|pos-?\d|escpos", re.I)


def support(d: dict) -> dict:
    """Perkiraan dukungan sebelum ditambahkan. Kepastian driver printer biasa baru diketahui saat antrean CUPS dibuat."""
    name = f"{d.get('name', '')}"
    if d.get("vid") == "0a5f":
        return {"ok": False, "note": "Printer Zebra memakai bahasa ZPL, belum didukung (hanya TSPL)"}
    if UNSUPPORTED.search(name):
        return {"ok": False, "note": "Printer struk ESC/POS belum didukung"}
    if d.get("kind") == "thermal":
        return {"ok": True, "note": "Printer label · dikirim langsung (TSPL)"}
    return {"ok": True, "note": "Printer biasa · driver dicari otomatis saat ditambahkan"}


def check(p: dict) -> str:
    """Cek nyata: USB + status antrean CUPS. Kembalikan ringkasan untuk ditampilkan."""
    d = _match(p, scan())
    p["on"] = bool(d)
    if d:
        p["_dev"] = d
        p["usbid"], p["port"], p["seen"] = f"{d['vid']}:{d['pid']}", f"USB bus {d['bus']} · perangkat {d['dev']}", int(time.time() * 1000)
    p["checked"] = int(time.time() * 1000)
    if not d:
        return "Tidak terdeteksi di USB. Cek kabel dan pastikan printer menyala."
    if p["kind"] == "thermal":
        return "Tersambung. Printer label siap menerima data."
    if not shutil.which("lpstat"):
        return "Tersambung di USB, tapi layanan cetak (CUPS) tidak tersedia di sistem ini."
    if not p.get("queue"):
        threading.Thread(target=ensure_queue, args=(p["id"],), daemon=True).start()
        return "Tersambung. Antrean cetak sedang disiapkan…"
    try:
        out = _run(["lpstat", "-p", p["queue"]], 15).stdout.lower()
    except Exception:  # noqa: BLE001
        out = ""
    p["cupsst"] = "disabled" if "disabled" in out else "printing" if "printing" in out else "idle" if "idle" in out else "?"
    return {"idle": "Tersambung dan siap.", "printing": "Tersambung, sedang mencetak.", "disabled": "Antrean cetak dinonaktifkan CUPS. Coba cabut lalu colok lagi."}.get(p["cupsst"], "Tersambung.")


def _match(p: dict, devs: list[dict]):
    d = next((d for d in devs if d["key"] == p.get("usb")), None)
    if d:
        return d
    vp = ":".join((p.get("usb") or "::").split(":")[:2])
    same = [d for d in devs if d["key"].startswith(vp + ":")]
    return same[0] if len(same) == 1 else None


def _sig(x):
    return [(p["id"], p.get("on"), p.get("err")) for p in x]


def loop():
    last = None
    while True:
        try:
            devs = scan()
            with store.LOCK:
                before = (_sig(store.S["printers"]), [d["usb"] for d in store.S["usbNew"]])
                used = set()
                for p in store.S["printers"]:
                    d = _match(p, devs)
                    p["on"] = bool(d)
                    if d:
                        used.add(d["key"])
                        p["_dev"] = d
                        p["usbid"], p["port"], p["seen"] = f"{d['vid']}:{d['pid']}", f"USB bus {d['bus']} · perangkat {d['dev']}", int(time.time() * 1000)
                        if p["kind"] == "inkjet" and not p.get("queue") and time.time() - p.get("_try", 0) > 60:
                            p["_try"] = time.time()
                            threading.Thread(target=ensure_queue, args=(p["id"],), daemon=True).start()
                store.S["usbNew"] = [{"id": "u" + re.sub(r"\W", "", d["key"])[:40], "name": d["name"], "kind": d["kind"], "usb": d["key"], "scan": d["scan"],
                                      "usbid": f"{d['vid']}:{d['pid']}", "port": f"USB bus {d['bus']} · perangkat {d['dev']}", **support(d)}
                                     for d in devs if d["key"] not in used and d["key"] not in store.S["ignored"]]
                after = (_sig(store.S["printers"]), [d["usb"] for d in store.S["usbNew"]])
            if after != before or last is None:
                store.publish("printers", "usbNew")
            last = after
        except Exception as e:  # noqa: BLE001
            print("usb scan:", e, flush=True)
        time.sleep(config.USB_SCAN_INTERVAL)


# ---------- CUPS untuk printer biasa (Epson dsb.) ----------
_qlock = threading.Lock()


def _run(cmd, timeout=40):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def ensure_queue(pid: str):
    with _qlock:
        p = next((x for x in store.S["printers"] if x["id"] == pid), None)
        if not p or p.get("queue") or not shutil.which("lpadmin"):
            if p and not shutil.which("lpadmin"):
                p["err"] = "Layanan cetak belum siap"
            return
        d = p.get("_dev") or {}
        model = re.sub(r"^(epson|canon|hp|brother)\s+", "", d.get("name", p["name"]), flags=re.I).strip()
        try:
            uris = [l.split()[1] for l in _run(["lpinfo", "--include-schemes", "usb", "-v"]).stdout.splitlines() if len(l.split()) > 1]
            uri = next((u for u in uris if d.get("serial") and d["serial"] in u), None) or next((u for u in uris if model.split()[0].lower() in u.lower()), None)
            if not uri:
                p["err"] = "Printer belum terbaca layanan cetak, coba cabut lalu colok lagi"
                return
            models = _run(["lpinfo", "-m"], 90).stdout.splitlines()
            key = model.split()[0].lower()
            cand = [l.split()[0] for l in models if key and re.search(rf"\b{re.escape(key)}\b", l, re.I)]
            rank = lambda m: (0 if "202101w" in m or "epson-inkjet-printer" in m else 1 if "escpr" in m else 2 if "gutenprint" in m else 3)
            cand.sort(key=rank)
            if not cand:
                p["err"] = "Driver printer ini belum tersedia"
                if not p.get("_warned"):
                    p["_warned"] = True
                    store.toast(f"Driver {p['name']} belum tersedia, printer ini belum bisa dipakai.", "er")
                return
            q = "cetakin_" + re.sub(r"\W", "", pid)
            r = _run(["lpadmin", "-p", q, "-E", "-v", uri, "-m", cand[0], "-o", "printer-error-policy=retry-job"], 60)
            if r.returncode != 0:
                p["err"] = "Gagal menyiapkan printer"
                print("lpadmin:", r.stderr, flush=True)
                return
            _run(["cupsenable", q])
            _run(["cupsaccept", q])
            p["queue"], p["err"], p["model"] = q, None, cand[0]
        except Exception as e:  # noqa: BLE001
            p["err"] = "Gagal menyiapkan printer"
            print("ensure_queue:", e, flush=True)
        finally:
            store.publish("printers")


# ---------- kirim data mentah ke printer label (TSPL) ----------
def write_raw(p: dict, data: bytes):
    dev_path = os.getenv("THERMAL_DEVICE")
    if dev_path and os.path.exists(dev_path):
        with open(dev_path, "wb", buffering=0) as f:
            f.write(data)
        return
    import usb.core  # pyusb
    import usb.util
    d = p.get("_dev") or {}
    if not d:
        raise IOError("Printer tidak tersambung")
    vid, pid = int(d["vid"], 16), int(d["pid"], 16)
    dev = None
    for x in usb.core.find(find_all=True, idVendor=vid, idProduct=pid):
        if str(x.bus) == d.get("bus") and str(x.address) == d.get("dev"):
            dev = x
            break
    dev = dev or usb.core.find(idVendor=vid, idProduct=pid)
    if dev is None:
        raise IOError("Printer tidak tersambung")
    cfg = dev.get_active_configuration()
    intf = next(i for i in cfg if i.bInterfaceClass == 7)
    num = intf.bInterfaceNumber
    try:
        if dev.is_kernel_driver_active(num):
            dev.detach_kernel_driver(num)
    except (NotImplementedError, usb.core.USBError):
        pass
    ep = usb.util.find_descriptor(intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT)
    try:
        for i in range(0, len(data), 4096):
            ep.write(data[i:i + 4096], timeout=20000)
    finally:
        usb.util.dispose_resources(dev)


# ---------- scanner (SANE) ----------
def scanner_device() -> str | None:
    if not shutil.which("scanimage"):
        return None
    try:
        out = _run(["scanimage", "-f", "%d%n"], 30).stdout.split()
    except Exception:  # noqa: BLE001
        return None
    return next((d for d in out if "epson" in d.lower()), out[0] if out else None)

_DPIS: dict = {}

def scanner_dpis(dev: str) -> list[int]:
    """Resolusi yang dilaporkan scanner lewat SANE (scanimage -A). Kosong kalau tidak terbaca."""
    if dev in _DPIS:
        return _DPIS[dev]
    out = []
    try:
        txt = _run(["scanimage", "-d", dev, "-A"], 30).stdout
        m = re.search(r"--resolution\s+([^\[\n]+)", txt)
        if m:
            spec = m.group(1).replace("dpi", "").strip()
            if ".." in spec:  # rentang, mis. 50..1200
                lo, hi = (int(float(x)) for x in re.findall(r"\d+(?:\.\d+)?", spec)[:2])
                out = [d for d in (75, 100, 150, 200, 240, 300, 400, 600, 1200, 2400) if lo <= d <= hi]
            else:
                out = sorted({int(x) for x in re.findall(r"\d+", spec)})
    except Exception:  # noqa: BLE001
        out = []
    _DPIS[dev] = out
    return out
