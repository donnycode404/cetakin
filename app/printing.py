"""Pekerja antrean: menyusun halaman, mengirim ke printer, menghitung progres dan jeda."""
import json
import re
import subprocess
import threading
import time

import pymupdf
from PIL import Image

from . import config, files, store, usb

MM = 72 / 25.4
MARGIN = {"none": 0, "min": 3, "narrow": 12.7, "normal": 10, "moderate": 19.05, "wide": 20}
GRID = {1: (1, 1), 2: (1, 2), 4: (2, 2), 6: (2, 3), 8: (2, 4), 9: (3, 3), 16: (4, 4)}
PHOTO = {"2x3": (20, 30), "3x4": (30, 40), "4x6": (40, 60), "3R": (89, 127), "4R": (102, 152), "5R": (127, 178)}


class Cancelled(Exception):
    pass


def tpl(cat, tid):
    t = next((t for t in store.S["tpls"][cat] if t["id"] == tid), None) or store.S["tpls"][cat][0]
    return t["w"], t["h"]


def prn(pid):
    return next((p for p in store.S["printers"] if p["id"] == pid), None)


# ---------- penyusun halaman ----------
def doc_pages(n_src: int, c: dict) -> list[int]:
    """Urutan halaman yang dicetak sesuai setelan (rentang, ganjil/genap, terbalik)."""
    pages = list(range(1, n_src + 1))
    if c.get("range") == "custom":
        out = []
        for part in str(c.get("custom", "")).split(","):
            m = re.match(r"^\s*(\d+)\s*(?:-\s*(\d*))?\s*$", part)
            if not m:
                continue
            a = int(m.group(1))
            b = a if m.group(2) is None else (int(m.group(2)) if m.group(2) else n_src)
            out += [i for i in range(a, min(b, n_src) + 1) if i >= 1]
        pages = out
    sub = c.get("subset", "all")
    if sub == "odd":
        pages = [n for n in pages if n % 2]
    elif sub == "even":
        pages = [n for n in pages if not n % 2]
    if c.get("reverse"):
        pages = pages[::-1]
    return pages


def _margins(c, pps):
    if c.get("margin") == "custom":
        return tuple(max(0.0, float(c.get(k, 10) or 0)) * MM for k in ("mt", "mb", "ml", "mr"))
    m = MARGIN.get(c.get("margin", "normal"), 10) * MM
    return (m, m, m, m)


def compose_part(part, out: pymupdf.Document | None = None, only_first=False) -> tuple[pymupdf.Document, int]:
    """Satu dokumen jadi lembar-lembar siap cetak. Dipakai cetak DAN pratinjau, supaya hasilnya sama.
    Kembalian: (dokumen, jumlah lembar sisi depan bila bolak-balik manual, selain itu 0)."""
    out = out if out is not None else pymupdf.open()
    c = part["cfg"]
    src = pymupdf.open(files.pdf_path(part["fid"]))
    plist = part.get("plist") or doc_pages(src.page_count, c)
    pages = [n for n in plist if 1 <= n <= src.page_count]
    pw, ph = tpl("doc", c.get("paper", "A4"))
    sp0 = src[pages[0] - 1].rect if pages else src[0].rect
    o = c.get("orient", "auto")
    if o == "auto":
        o = "l" if sp0.width > sp0.height else "p"
    W, H = (ph * MM, pw * MM) if o == "l" else (pw * MM, ph * MM)
    pps = int(c.get("pps", 1)) if int(c.get("pps", 1)) in GRID else 1
    gc, gr = GRID[pps]
    if W > H and pps in (2, 6, 8):
        gc, gr = gr, gc
    mt, mb, ml, mr = _margins(c, pps)
    gap = 4 * MM if pps > 1 else 0
    aw, ah = W - ml - mr, H - mt - mb
    cw, ch = (aw - gap * (gc - 1)) / gc, (ah - gap * (gr - 1)) / gr
    copies = max(1, min(99, int(c.get("copies", 1))))
    seq = pages * copies if c.get("collate", True) else [n for n in pages for _ in range(copies)]
    sheets = [seq[i:i + pps] for i in range(0, len(seq), pps)]
    back = 0
    if c.get("sides") == "manual" and len(sheets) > 1:
        back = len(sheets[0::2])
        sheets = sheets[0::2] + sheets[1::2][::-1]
    if only_first:
        sheets = sheets[:1]
    vorder = c.get("porder") == "v"
    for si, sh in enumerate(sheets):
        pg = out.new_page(width=W, height=H)
        for k, n in enumerate(sh):
            col, row = (k // gr, k % gr) if vorder else (k % gc, k // gc)
            x0, y0 = ml + col * (cw + gap), mt + row * (ch + gap)
            cell = pymupdf.Rect(x0, y0, x0 + cw, y0 + ch)
            sp = src[n - 1].rect
            rot = pps > 1 and (sp.width > sp.height) != (cw > ch)
            ew, eh = (sp.height, sp.width) if rot else (sp.width, sp.height)
            fit = min(cw / ew, ch / eh)
            sc = c.get("scale", "fit")
            k2 = fit if pps > 1 or sc == "fit" else 1.0 if sc == "100" else fit * 0.95 if sc == "print" else float(c.get("pct", 100)) / 100
            w, h = ew * k2, eh * k2
            r = pymupdf.Rect(cell.x0 + (cw - w) / 2, cell.y0 + (ch - h) / 2, 0, 0)
            r.x1, r.y1 = r.x0 + w, r.y0 + h
            pg.show_pdf_page(r, src, n - 1, keep_proportion=True, rotate=90 if rot else 0)
            if c.get("pborder") and pps > 1:
                pg.draw_rect(cell, color=(0.6, 0.6, 0.6), width=0.4)
        if back and si >= back and c.get("flip") == "short":
            pg.set_rotation(180)
    src.close()
    return out, back


def compose_doc(parts) -> pymupdf.Document:
    out = pymupdf.open()
    for part in parts:
        _, b = compose_part(part, out)
        part["_back"] = b
    return out


def foto_layout(c) -> dict:
    """Posisi kotak foto (mm). Rumus yang sama dipakai browser (index.html: fotoLayout)."""
    pw, ph = tpl("foto", c.get("paper", "A4"))
    if c.get("orient") == "l":
        pw, ph = ph, pw
    if c.get("size") == "kustom":
        w, h = max(10.0, float(c.get("cw", 35))), max(10.0, float(c.get("ch", 45)))
    else:
        w, h = PHOTO.get(c.get("size", "3x4"), (30, 40))
    if c.get("rot"):
        w, h = h, w
    mg, gap = max(0.0, float(c.get("margin", 5))), max(0.0, float(c.get("gap", 2)))
    cols = max(0, int((pw - 2 * mg + gap) // (w + gap)))
    rows = max(0, int((ph - 2 * mg + gap) // (h + gap)))
    skip = min(int(c.get("skip", 0)), rows)
    gw = cols * w + max(0, cols - 1) * gap
    x0, y0 = (pw - gw) / 2, mg + skip * (h + gap)
    rects = [(x0 + k * (w + gap), y0 + r * (h + gap), w, h) for r in range(rows - skip) for k in range(cols)]
    return {"pw": pw, "ph": ph, "w": w, "h": h, "cols": cols, "rows": rows, "skip": skip, "rects": rects}


def compose_foto(fids, c) -> pymupdf.Document:
    import io
    L = foto_layout(c)
    out = pymupdf.open()
    pg = out.new_page(width=L["pw"] * MM, height=L["ph"] * MM)
    slots = c.get("slots") or []
    cache = {}
    for i, (x, y, w, h) in enumerate(L["rects"]):
        fid = slots[i] if i < len(slots) else None
        f = files.file_by_id(fid) if isinstance(fid, str) else None
        if not f:
            continue
        rect = pymupdf.Rect(x * MM, y * MM, (x + w) * MM, (y + h) * MM)
        key = (fid, round(w, 2), round(h, 2), c.get("fit", "cover"))
        if key not in cache:
            img = Image.open(files.original(f)).convert("RGB")
            tw, iw = w / h, img.width / img.height
            if c.get("fit", "cover") == "cover":
                if iw > tw:
                    nw = int(img.height * tw)
                    img = img.crop(((img.width - nw) // 2, 0, (img.width - nw) // 2 + nw, img.height))
                else:
                    nh = int(img.width / tw)
                    img = img.crop((0, (img.height - nh) // 2, img.width, (img.height - nh) // 2 + nh))
            img.thumbnail((int(w / 25.4 * 300), int(h / 25.4 * 300)))
            b = io.BytesIO()
            img.save(b, "JPEG", quality=93)
            cache[key] = b.getvalue()
        pg.insert_image(rect, stream=cache[key], keep_proportion=True)
        cut = c.get("cut", "garis")
        grey = (0.55, 0.55, 0.55)
        if cut == "garis":
            pg.draw_rect(rect, color=grey, width=0.5)
        elif cut == "tanda":
            d, o = 3 * MM, 0.8 * MM
            for px, py, sx, sy in ((rect.x0, rect.y0, -1, -1), (rect.x1, rect.y0, 1, -1), (rect.x0, rect.y1, -1, 1), (rect.x1, rect.y1, 1, 1)):
                pg.draw_line((px + sx * o, py), (px + sx * (o + d), py), color=grey, width=0.5)
                pg.draw_line((px, py + sy * o), (px, py + sy * (o + d)), color=grey, width=0.5)
    return out


def resi_items(fids, c) -> list[tuple[str, int]]:
    """(fid, halaman) untuk tiap label, sesuai pilihan halaman + salinan."""
    out = []
    for fid in fids:
        f = files.file_by_id(fid)
        n = int((f or {}).get("pages") or 1)
        pages = doc_pages(n, {"range": "custom", "custom": c.get("pcustom", "")}) if c.get("prange") == "custom" else list(range(1, n + 1))
        out += [(fid, p) for p in pages]
    if c.get("order") == "desc":
        out = out[::-1]
    k = max(1, min(20, int(c.get("copies", 1))))
    return [x for x in out for _ in range(k)]


def compose_resi_a4(items) -> pymupdf.Document:
    out = pymupdf.open()
    W, H = 210 * MM, 297 * MM
    for i in range(0, len(items), 4):
        pg = out.new_page(width=W, height=H)
        for k, (fid, pno) in enumerate(items[i:i + 4]):
            cell = pymupdf.Rect((k % 2) * W / 2, (k // 2) * H / 2, (k % 2 + 1) * W / 2, (k // 2 + 1) * H / 2) + (14, 14, -14, -14)
            with pymupdf.open(files.pdf_path(fid)) as s:
                pg0 = s[max(0, min(pno - 1, s.page_count - 1))]
                clip = files.content_rect(pg0)
                rot = 90 if clip.width > clip.height else 0
                pg.show_pdf_page(cell, s, pg0.number, clip=clip, rotate=rot)
    return out


# ---------- driver ----------
def tspl_label(img: Image.Image, w_mm, h_mm, gap, dens, speed, sensor) -> bytes:
    wb = (img.width + 7) // 8
    pad = Image.new("1", (wb * 8, img.height), 1)
    pad.paste(img, (0, 0))
    gapcmd = f"GAP {gap:g} mm,0 mm" if sensor == "gap" else ("BLINE 3 mm,0 mm" if sensor == "bline" else "GAP 0 mm,0 mm")
    head = (f"SIZE {w_mm:g} mm,{h_mm:g} mm\r\n{gapcmd}\r\nDIRECTION 1,0\r\nREFERENCE 0,0\r\nOFFSET 0 mm\r\n"
            f"DENSITY {max(0, min(15, round(dens * 15 / 100)))}\r\nSPEED {int(speed)}\r\nSET TEAR ON\r\nCLS\r\n")
    return head.encode() + f"BITMAP 0,0,{wb},{img.height},0,".encode() + pad.tobytes() + b"\r\nPRINT 1,1\r\n"


def lp_submit(p, pdf_bytes: bytes, title: str, opts: list[str]) -> str:
    path = config.TMP / f"{store.nid('lp')}.pdf"
    path.write_bytes(pdf_bytes)
    cmd = ["lp", "-d", p["queue"], "-t", title]
    for o in opts:
        cmd += ["-o", o]
    r = subprocess.run(cmd + [str(path)], capture_output=True, text=True, timeout=60)
    path.unlink(missing_ok=True)
    m = re.search(r"request id is (\S+)", r.stdout)
    if r.returncode or not m:
        raise RuntimeError((r.stderr or r.stdout or "gagal mengirim ke printer").strip()[-200:])
    return m.group(1)


def lp_problem(jobid: str, queue: str) -> str | None:
    """Alasan kalau job CUPS berhenti karena error (driver/USB), selain itu None."""
    try:
        out = subprocess.run(["lpstat", "-l", "-o", queue], capture_output=True, text=True, timeout=20).stdout
    except Exception:  # noqa: BLE001
        return None
    block, on = [], False
    for line in out.splitlines():
        if line and not line[0].isspace():
            on = line.split()[0] == jobid
            continue
        if on:
            block.append(line.strip())
    txt = " ".join(block).lower()
    if re.search(r"filter error|backend error|job-stopped|job-aborted|aborted|stopped", txt):
        return "Driver printer gagal memproses dokumen" if "filter" in txt else "Printer menolak cetakan"
    return None


def lp_done(jobid: str) -> bool:
    r = subprocess.run(["lpstat", "-W", "not-completed", "-o"], capture_output=True, text=True, timeout=20)
    return jobid not in r.stdout


def lp_options(p, j, media_mm):
    o = [f"media=Custom.{media_mm[0]:g}x{media_mm[1]:g}mm", "fit-to-page=false", "print-scaling=none"]
    c = j.get("cfg") or {}
    if c.get("color") == "gray":
        o += ["print-color-mode=monochrome", "ColorModel=Gray"]
    q = c.get("quality")
    if q:
        o.append("print-quality=" + {"draft": "3", "std": "4", "high": "5"}.get(q, "4"))
    named = {(210, 297): "A4", (148, 210): "A5", (216, 279): "Letter", (216, 356): "Legal", (102, 152): "4x6", (127, 178): "5x7"}
    nm = named.get((round(media_mm[0]), round(media_mm[1])))
    if nm:
        o[0] = f"media={nm}"
    return o


# ---------- pekerja ----------
def _job(jid):
    return next((x for x in store.S["queue"] if x["id"] == jid), None)


def _wait_ok(j, p):
    """Tunggu selama antrean dijeda / printer dicabut. Lempar Cancelled kalau job dihapus."""
    while True:
        if not _job(j["id"]):
            raise Cancelled
        if not store.S["paused"] and p.get("on") and not j.get("hold"):
            return
        time.sleep(0.5)


def _after_sheet(j):
    r = j.get("rule") or {}
    every, ps = int(r.get("every") or 0), int(r.get("ps") if r.get("ps") is not None else (r.get("pause") or 0) * 60)
    if every and ps and j["done"] % every == 0 and j["done"] < j["total"]:
        j["cool"] = ps
        store.publish("queue")
        while j.get("cool", 0) > 0:
            if not _job(j["id"]):
                raise Cancelled
            time.sleep(1)
            if not store.S["paused"]:
                j["cool"] = max(0, j["cool"] - 1)
                store.publish("queue")


FAKE = bool(__import__("os").getenv("CETAKIN_FAKE_USB"))  # uji tanpa printer: progres disimulasikan, tidak ada yang dikirim


def _fake_run(j, p):
    if j.get("kind") == "resi" and p["kind"] == "thermal":
        j["total"], j["est"] = len(resi_items(j["fids"], j.get("cfg") or {})), 2
    elif j.get("kind") == "doc":
        j["total"], j["est"] = compose_doc(json.loads(json.dumps(j["parts"]))).page_count, 5
    else:
        j["est"] = 6
    store.publish("queue")
    back = 0
    if j.get("kind") == "doc" and len(j["parts"]) == 1 and j["parts"][0]["cfg"].get("sides") == "manual":
        n = j["total"]
        back = (n + 1) // 2 if n > 1 else 0
    while j["done"] < j["total"]:
        _wait_ok(j, p)
        if back and j["done"] == back and not j.get("flipped"):
            j["hold"], j["flipped"] = "flip", True
            store.publish("queue")
            _wait_ok(j, p)
        t0 = time.time()
        while time.time() - t0 < j["est"]:
            if not _job(j["id"]):
                raise Cancelled
            time.sleep(0.2)
        j["done"] += 1
        store.publish("queue")
        _after_sheet(j)


def run_job(j):
    p = prn(j["printer"])
    if not p:
        raise RuntimeError("Printer sudah dihapus")
    if FAKE:
        return _fake_run(j, p)
    if j.get("kind") == "resi" and p["kind"] == "thermal":
        c = j.get("cfg") or {}
        w, h = tpl("resi", c.get("size", "100x150"))
        labels = resi_items(j["fids"], c)
        j["total"], j["est"] = len(labels), 2
        store.publish("queue")
        for i in range(j["done"], len(labels)):
            _wait_ok(j, p)
            img = files.resi_image(labels[i][0], w, h, c, config.THERMAL_DPI, labels[i][1])
            data = tspl_label(img, w, h, float(c.get("gap", 3)), int(c.get("dens", 60)), int(c.get("speed", 4)), c.get("sensor", "gap"))
            for attempt in range(60):
                try:
                    usb.write_raw(p, data)
                    break
                except Exception as e:  # noqa: BLE001
                    if attempt == 0:
                        store.toast(f"{p['name']}: {e}. Menunggu printer…", "er")
                    time.sleep(2)
                    _wait_ok(j, p)
            else:
                raise RuntimeError("Printer label tidak merespons")
            j["done"] = i + 1
            store.publish("queue")
            _after_sheet(j)
        return
    if not p.get("queue"):
        raise RuntimeError(p.get("err") or "Printer belum siap dipakai")
    if j.get("kind") == "doc":
        doc = compose_doc(j["parts"])
        back = sum(x.get("_back", 0) for x in j["parts"]) if len(j["parts"]) == 1 else 0
        c0 = j["parts"][0]["cfg"]
        media = tpl("doc", c0.get("paper", "A4"))
        j["cfg"] = c0
    elif j.get("kind") == "foto":
        doc, back = compose_foto(j["fids"], j["cfg"]), 0
        media = tpl("foto", j["cfg"].get("paper", "A4"))
    else:
        doc, back, media = compose_resi_a4(resi_items(j["fids"], j.get("cfg") or {})), 0, (210, 297)
    j["total"] = doc.page_count
    store.publish("queue")
    opts = lp_options(p, j, media)
    est = 25 if j.get("kind") == "foto" else 9
    j["est"] = est
    while j["done"] < j["total"]:
        _wait_ok(j, p)
        if back and j["done"] == back and not j.get("flipped"):
            j["hold"], j["flipped"] = "flip", True
            store.publish("queue")
            store.toast("Halaman depan selesai. Balik kertas, masukkan lagi, lalu tekan Lanjut di Antrean.")
            _wait_ok(j, p)
        r = j.get("rule") or {}
        every = int(r.get("every") or 0)
        chunk = min(5, j["total"] - j["done"])
        if every:
            chunk = min(chunk, every - j["done"] % every)
        if back and j["done"] < back:
            chunk = min(chunk, back - j["done"])
        part = pymupdf.open()
        part.insert_pdf(doc, from_page=j["done"], to_page=j["done"] + chunk - 1)
        lpid = lp_submit(p, part.tobytes(garbage=3, deflate=True), f"cetakin-{j['id']}", opts)
        base, t0 = j["done"], time.time()
        while True:
            if not _job(j["id"]):
                subprocess.run(["cancel", lpid], capture_output=True)
                raise Cancelled
            if lp_done(lpid):
                break
            if time.time() - t0 > 8 and int(time.time() - t0) % 6 < 2:
                why = lp_problem(lpid, p["queue"])
                if why:
                    subprocess.run(["cancel", lpid], capture_output=True)
                    raise RuntimeError(why)
            est_done = base + min(chunk - 1, int((time.time() - t0) / est))
            if est_done != j["done"]:
                j["done"] = est_done
                store.publish("queue")
            time.sleep(1.5)
        j["done"] = base + chunk
        store.publish("queue")
        _after_sheet(j)


def worker():
    while True:
        time.sleep(0.5)
        try:
            with store.LOCK:
                if store.S["paused"]:
                    continue
                j = next((x for x in store.S["queue"] if x["status"] == "printing"), None)
                if not j:
                    j = next((x for x in store.S["queue"] if x["status"] == "waiting" and (prn(x["printer"]) or {}).get("on")), None)
                    if not j:
                        continue
                    j["status"] = "printing"
                    j.setdefault("done", 0)
            store.publish("queue")
            try:
                run_job(j)
                with store.LOCK:
                    if _job(j["id"]):
                        store.S["queue"].remove(j)
                        j["status"], j["at"] = "done", int(time.time() * 1000)
                        j.pop("hold", None)
                        store.S["hist"] = [j] + store.S["hist"][:49]
                store.toast("Selesai: " + j["name"], "ok")
            except Cancelled:
                pass
            except Exception as e:  # noqa: BLE001
                with store.LOCK:
                    if _job(j["id"]):
                        store.S["queue"].remove(j)
                        j["status"], j["err"], j["at"] = "error", str(e)[:200], int(time.time() * 1000)
                        store.S["hist"] = [j] + store.S["hist"][:49]
                store.toast(f"Gagal mencetak {j['name']}: {e}", "er")
            store.publish("queue", "hist")
        except Exception as e:  # noqa: BLE001
            print("worker:", e, flush=True)
            time.sleep(2)
