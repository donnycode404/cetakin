"""Simpan upload, konversi ke PDF, gambar halaman untuk pratinjau, dan render resi."""
import io
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

try:  # foto iPhone (HEIC/HEIF) dan AVIF
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:  # pragma: no cover
    pass

from . import config, store

class UserError(RuntimeError):
    """Pesan yang aman ditampilkan ke pengguna."""

MM = 72 / 25.4
DOC_EXT = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "odt", "ods", "odp", "rtf", "csv"}
IMG_EXT = {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff", "gif", "heic", "heif", "avif"}
CONVERT_EXT = {"heic", "heif", "avif", "tif", "tiff", "bmp", "gif", "webp"}  # diubah ke JPEG/PNG saat upload agar bisa tampil di semua browser
ALLOWED_EXT = sorted(DOC_EXT | IMG_EXT)  # dikirim ke browser supaya daftar format di halaman selalu sama dengan server
RESI_NAME = re.compile(r"resi|spx|j&t|jnt|jne|sicepat|anteraja|label|awb|shipping|waybill", re.I)
RESI_TEXT = re.compile(r"no\.?\s*resi|shopee|tokopedia|tiktok|j&t|jne|sicepat|spx|anteraja|ninja|lazada|penerima|pengirim", re.I)
_lo = threading.Lock()
COLORS = ["#2f6bd8", "#c8473f", "#2a9d6f", "#8a5cd6", "#d58b1d"]


def fdir(fid: str) -> Path:
    return config.FILES / fid


def ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", (name or "file").strip())[:150]
    return name or "file"


def original(f: dict) -> Path:
    return fdir(f["id"]) / f"original.{ext(f['name']) or 'bin'}"


def pdf_path(fid: str) -> Path:
    return fdir(fid) / "document.pdf"


def human(n: int) -> str:
    return f"{n / 1e6:.1f} MB".replace(".", ",") if n >= 1e6 else f"{max(1, round(n / 1e3))} KB"


def file_by_id(fid: str):
    return next((f for f in store.S["files"] if f["id"] == fid), None)


def add_upload(name: str, data_path: Path, folder: str) -> dict:
    name = safe_name(name)
    e = ext(name)
    if e not in DOC_EXT | IMG_EXT:
        raise ValueError(f"{name} ditolak: bukan dokumen atau foto")
    if e in CONVERT_EXT:
        try:
            with Image.open(data_path) as im:
                im = ImageOps.exif_transpose(im)
                alpha = im.mode in ("RGBA", "LA", "P") and "transparency" in im.info or im.mode in ("RGBA", "LA")
                out = data_path.with_suffix(".png" if alpha else ".jpg")
                (im.convert("RGBA") if alpha else im.convert("RGB")).save(out, "PNG" if alpha else "JPEG", **({} if alpha else {"quality": 95}))
            data_path.unlink(missing_ok=True)
            data_path = out
            name = re.sub(r"\.[^.]+$", "", name) + out.suffix
            e = ext(name)
        except Exception:
            raise ValueError(f"{name} ditolak: format foto tidak bisa dibaca")
    fid = store.nid("f")
    fdir(fid).mkdir(parents=True, exist_ok=True)
    size = data_path.stat().st_size
    photo = e in IMG_EXT
    f = {"id": fid, "name": name, "kind": "photo" if photo else ("resi" if RESI_NAME.search(name) else "doc"),
         "pages": 1 if photo else 0, "bytes": size, "size": human(size), "folder": folder, "tags": [],
         "ts": int(time.time() * 1000), "t": "baru saja", "c": COLORS[hash(fid) % len(COLORS)],
         "src": f"/api/files/{fid}/raw" if photo else None, "st": "proc"}
    shutil.move(str(data_path), original(f))
    with store.LOCK:
        if folder not in store.S["folders"]:
            store.S["folders"].append(folder)
        store.S["files"].insert(0, f)
    store.publish("files", "folders")
    threading.Thread(target=_process, args=(fid,), daemon=True).start()
    return f


def to_pdf(src: Path, dst: Path):
    e = src.suffix.lower().lstrip(".")
    if e == "pdf":
        shutil.copyfile(src, dst)
        return
    if e in IMG_EXT:
        img = Image.open(src)
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.save(dst, "PDF", resolution=300)
        return
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise UserError("Pengubah dokumen belum tersedia")
    with _lo, tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / f"input.{e}"
        shutil.copyfile(src, work)
        subprocess.run([soffice, "--headless", "--norestore", "--nolockcheck", f"-env:UserInstallation=file://{tmp}/p",
                        "--convert-to", "pdf", "--outdir", tmp, str(work)], capture_output=True, timeout=240)
        out = Path(tmp) / "input.pdf"
        if not out.exists():
            raise UserError("File tidak bisa dibuka. Coba simpan ulang sebagai PDF.")
        shutil.move(str(out), dst)


def _process(fid: str):
    f = file_by_id(fid)
    if not f:
        return
    try:
        to_pdf(original(f), pdf_path(fid))
        with pymupdf.open(pdf_path(fid)) as d:
            if d.needs_pass:
                raise UserError("PDF terkunci password. Buka kuncinya dulu, lalu upload lagi.")
            pages = d.page_count
            kind = f["kind"]
            if kind == "doc" and pages <= 2 and ext(f["name"]) == "pdf":
                txt = d[0].get_text()[:3000]
                if len(RESI_TEXT.findall(txt)) >= 2:
                    kind = "resi"
        with store.LOCK:
            f.update(pages=pages, kind=kind, st="ok")
    except Exception as e:  # noqa: BLE001
        msg = str(e) if isinstance(e, UserError) else "File rusak atau formatnya tidak sesuai isinya. Coba simpan ulang lalu upload lagi."
        print(f"proses {fid} gagal: {e}", flush=True)
        with store.LOCK:
            f.update(st="err", err=msg[:200])
        store.toast(f"{f['name']}: {msg}", "er")
    store.publish("files")


def page_png(fid: str, n: int, width: int) -> Path:
    width = max(60, min(int(width), 1600))
    cache = fdir(fid) / "cache"
    cache.mkdir(exist_ok=True)
    out = cache / f"p{n}_{width}.png"
    if out.exists():
        return out
    with pymupdf.open(pdf_path(fid)) as d:
        n = max(1, min(n, d.page_count))
        pg = d[n - 1]
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(width / pg.rect.width, width / pg.rect.width), alpha=False)
        pix.save(out)
    return out


def delete(fid: str):
    shutil.rmtree(fdir(fid), ignore_errors=True)


# ---------- resi: potong area kosong, putar, skala -> gambar 1-bit seukuran label ----------
def content_rect(page: pymupdf.Page) -> pymupdf.Rect:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(0.5, 0.5), colorspace=pymupdf.csGRAY, alpha=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    box = ImageOps.invert(img).point(lambda v: 255 if v > 40 else 0).getbbox()
    if not box:
        return page.rect
    x0, y0, x1, y1 = (v / 0.5 for v in box)
    pad = 4
    return pymupdf.Rect(max(0, x0 - pad), max(0, y0 - pad), min(page.rect.width, x1 + pad), min(page.rect.height, y1 + pad))


def resi_image(fid: str, w_mm: float, h_mm: float, cfg: dict, dpi: int = 203, page: int = 1) -> Image.Image:
    """Hasil = gambar mode '1' seukuran label (titik printer)."""
    W, H = round(w_mm / 25.4 * dpi), round(h_mm / 25.4 * dpi)
    with pymupdf.open(pdf_path(fid)) as d:
        pg = d[max(0, min(page - 1, d.page_count - 1))]
        clip = content_rect(pg) if cfg.get("crop", True) else pg.rect
        cw, ch = clip.width, clip.height
        rot = bool(cfg.get("rot", True)) and ((cw > ch) != (w_mm > h_mm)) and abs(cw - ch) > 8
        if rot:
            cw, ch = ch, cw
        scale_mode = cfg.get("scale", "fit")
        area_w, area_h = W * 0.96, H * 0.96
        fit = min(area_w / cw, area_h / ch)
        if scale_mode == "fill":
            k = max(W / cw, H / ch)
        elif scale_mode == "actual":
            k = dpi / 72
        elif scale_mode == "custom":
            k = dpi / 72 * max(10, min(400, float(cfg.get("pct", 100)))) / 100
        else:
            k = fit
        mat = pymupdf.Matrix(k, k).prerotate(90 if rot else 0)
        pix = pg.get_pixmap(matrix=mat, clip=clip, colorspace=pymupdf.csGRAY, alpha=False)
        src = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    canvas = Image.new("L", (W, H), 255)
    ox = round(float(cfg.get("ox", 0) or 0) / 25.4 * dpi)
    oy = round(float(cfg.get("oy", 0) or 0) / 25.4 * dpi)
    canvas.paste(src, ((W - src.width) // 2 + ox, (H - src.height) // 2 + oy))
    if cfg.get("raw"):
        return canvas
    return canvas.point(lambda v: 255 if v > dens_threshold(cfg.get("dens", 60)) else 0).convert("1")


def dens_threshold(dens) -> int:
    """Ambang hitam/putih label. Rumus yang sama dipakai pratinjau di browser (index.html: densThr)."""
    return 120 + int(max(0, min(100, int(dens))) * 1.1)


def resi_preview_png(fid: str, w_mm: float, h_mm: float, cfg: dict, page: int = 1) -> bytes:
    """Gambar abu-abu (belum di-threshold) pada 203 dpi: browser menerapkan ketebalan secara langsung."""
    img = resi_image(fid, w_mm, h_mm, {**cfg, "raw": True}, dpi=config.THERMAL_DPI, page=page)
    b = io.BytesIO()
    img.convert("L").save(b, "PNG")
    return b.getvalue()


def cleanup_loop():
    while True:
        time.sleep(3600)
        try:
            for p in config.TMP.glob("*"):
                if time.time() - p.stat().st_mtime > 6 * 3600:
                    shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
            if config.RETENTION_DAYS:
                lim = (time.time() - config.RETENTION_DAYS * 86400) * 1000
                with store.LOCK:
                    old = [f for f in store.S["files"] if f["folder"] == "Inbox" and f["ts"] < lim]
                    used = {x["file"] for x in store.S["shares"]}
                    old = [f for f in old if f["id"] not in used]
                    store.S["files"] = [f for f in store.S["files"] if f not in old]
                for f in old:
                    delete(f["id"])
                if old:
                    store.publish("files")
        except Exception as e:  # noqa: BLE001
            print("cleanup:", e, flush=True)
