"""CetakIn — server web: halaman, API, sinkron real-time, link share publik."""
import asyncio
import html
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time

import pymupdf
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from . import auth, config, files, printing, store, usb

ST = Path(__file__).parent / "static"
app = FastAPI(title="CetakIn", docs_url=None, redoc_url=None, openapi_url=None)
CODE_RE = re.compile(rf"^[{store.CODE_ALPHABET}]{{{config.SHARE_CODE_LENGTH}}}$")


@app.on_event("startup")
async def _start():
    store.set_loop(asyncio.get_running_loop())
    auth.init_account()
    with store.LOCK:  # antrean CUPS dibuat ulang tiap container start
        for p in store.S["printers"]:
            p.update(queue=None, err=None, on=False)
    for fn, name in ((usb.loop, "usb"), (printing.worker, "worker"), (files.cleanup_loop, "cleanup")):
        threading.Thread(target=fn, daemon=True, name=name).start()


def sid(req: Request):
    return req.cookies.get(auth.COOKIE)


def need(req: Request):
    if not auth.valid(sid(req)):
        raise HTTPException(401, "Silakan masuk dulu")


def body_json(raw: bytes) -> dict:
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "Data tidak valid")


def fget(fid: str) -> dict:
    f = files.file_by_id(fid)
    if not f:
        raise HTTPException(404, "File tidak ditemukan")
    return f


# ---------- halaman ----------
@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def index(req: Request):
    if not auth.valid(sid(req)):
        return RedirectResponse("/login", 303)
    return FileResponse(ST / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/login", response_class=HTMLResponse)
def login_page(req: Request):
    if auth.valid(sid(req)):
        return RedirectResponse("/", 303)
    return FileResponse(ST / "login.html", headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}")
def static(name: str):
    p = ST / name
    if "/" in name or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


@app.post("/api/login")
async def api_login(req: Request):
    ip = req.client.host if req.client else "?"
    if auth.throttled(ip):
        raise HTTPException(429, "Terlalu banyak percobaan. Coba lagi 5 menit lagi.")
    d = body_json(await req.body())
    s = auth.login(str(d.get("user", "")), str(d.get("pw", "")))
    if not s:
        auth.failed(ip)
        raise HTTPException(401, "Username atau password salah")
    r = JSONResponse({"ok": True})
    secure = req.url.scheme == "https"
    r.set_cookie(auth.COOKIE, s, max_age=config.SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=secure)
    return r


@app.get("/logout")
@app.post("/api/logout")
def api_logout(req: Request):
    auth.logout(sid(req))
    r = RedirectResponse("/login", 303) if req.method == "GET" else JSONResponse({"ok": True})
    r.delete_cookie(auth.COOKIE)
    return r


# ---------- state + sinkron ----------
@app.get("/api/state")
def api_state(req: Request):
    need(req)
    with store.LOCK:
        q = store.S["qr"]
        if not q.get("code") or q.get("exp", 0) < time.time():
            store.S["qr"] = {"code": store.new_code(), "exp": time.time() + 900, "folder": "Inbox"}
            store.save()
    return {"d": store.snapshot(), "me": {"user": store.S["acct"]["user"], "ver": store.S["acct"]["ver"]},
            "cfg": {"public": config.PUBLIC_BASE_URL, "local": config.LOCAL_BASE_URL or str(req.base_url).rstrip("/"),
                    "maxmb": config.MAX_UPLOAD_MB, "exts": files.ALLOWED_EXT, "demo": config.DEMO, "scan": int(config.USB_SCAN_INTERVAL), "qr": store.S["qr"]}}


@app.get("/api/events")
async def api_events(req: Request):
    need(req)
    q: asyncio.Queue = asyncio.Queue()
    store.add_listener(q)
    ver = store.S["acct"]["ver"]

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), 20)
                except asyncio.TimeoutError:
                    msg = None
                if await req.is_disconnected():
                    break
                if store.S["acct"]["ver"] != ver and not auth.valid(sid(req)):
                    yield "data: " + json.dumps({"type": "auth"}) + "\n\n"
                    break
                yield (": ping\n\n" if msg is None else "data: " + json.dumps(msg, ensure_ascii=False) + "\n\n")
        finally:
            store.remove_listener(q)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _clean_tags(t):
    out = []
    for x in t if isinstance(t, list) else []:
        x = re.sub(r"[^\w\- ]", "", str(x).lower()).strip()[:24]
        if x and x not in out:
            out.append(x)
    return out[:12]


@app.post("/api/sync")
async def api_sync(req: Request):
    """Terima perubahan dari klien. Hanya bagian yang boleh diubah klien yang dipakai."""
    need(req)
    d = body_json(await req.body()).get("d") or {}
    changed = []
    with store.LOCK:
        S = store.S
        if "folders" in d:
            lst = []
            for x in json.loads(d["folders"]):
                x = str(x).strip()[:40]
                if x and x not in lst:
                    lst.append(x)
            for f in S["files"]:
                if f["folder"] not in lst:
                    lst.append(f["folder"])
            S["folders"] = lst or ["Inbox"]
            changed.append("folders")
        if "files" in d:
            byid = {f["id"]: f for f in S["files"]}
            for cf in json.loads(d["files"]):
                sf = byid.get(cf.get("id"))
                if not sf:
                    continue
                name = files.safe_name(str(cf.get("name", sf["name"])))
                if files.ext(name) != files.ext(sf["name"]):
                    name = name.rsplit(".", 1)[0] + "." + files.ext(sf["name"])
                if name != sf["name"]:
                    sf["name"], sf["ts"] = name, int(time.time() * 1000)
                fo = str(cf.get("folder", sf["folder"])).strip()[:40] or "Inbox"
                sf["folder"] = fo
                if fo not in S["folders"]:
                    S["folders"].append(fo)
                    changed.append("folders")
                sf["tags"] = _clean_tags(cf.get("tags"))
            changed.append("files")
        if "shares" in d:
            byid = {x["id"]: x for x in S["shares"]}
            fids = {f["id"] for f in S["files"]}
            for cs in json.loads(d["shares"]):
                ss = byid.get(cs.get("id"))
                exp = cs.get("exp")
                exp = int(exp) if isinstance(exp, (int, float)) and 0 < exp <= 24 * 365 else None
                if ss:
                    if cs.get("tok") != ss["tok"]:
                        ss["tok"], ss["at"] = store.new_code(), int(time.time() * 1000)
                    ss.update(on=bool(cs.get("on")), dl=bool(cs.get("dl")), exp=exp)
                elif cs.get("file") in fids and not any(x["file"] == cs["file"] for x in S["shares"]) and str(cs.get("id", "")).isalnum():
                    S["shares"].insert(0, {"id": str(cs["id"])[:24], "file": cs["file"], "tok": store.new_code(), "exp": exp,
                                           "dl": bool(cs.get("dl", True)), "on": bool(cs.get("on", True)), "at": int(time.time() * 1000), "views": 0})
            changed.append("shares")
        if "printers" in d:
            byid = {p["id"]: p for p in S["printers"]}
            for cp in json.loads(d["printers"]):
                sp = byid.get(cp.get("id"))
                if not sp:
                    continue
                sp["name"] = str(cp.get("name", sp["name"])).strip()[:40] or sp["name"]
                k = cp.get("kind") if cp.get("kind") in ("thermal", "inkjet") else sp["kind"]
                if k != sp["kind"]:
                    sp["kind"], sp["queue"] = k, None
                if k == "thermal":
                    sp["w"] = max(40, min(120, int(cp.get("w") or 108)))
            changed.append("printers")
        if "tpls" in d:
            t = json.loads(d["tpls"])
            ok = {}
            for cat in ("doc", "resi", "foto"):
                lst = []
                for x in t.get(cat, []):
                    try:
                        w, h = float(x["w"]), float(x["h"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if not (20 <= w <= 600 and 20 <= h <= 600) or not str(x.get("id", "")).strip():
                        continue
                    lst.append({"id": str(x["id"])[:24], "name": str(x.get("name", x["id"]))[:40], "w": w, "h": h,
                                "on": 1 if x.get("on") else 0, "def": x.get("def") if isinstance(x.get("def"), dict) else {}})
                if not any(x["on"] for x in lst):
                    lst = S["tpls"][cat]
                ok[cat] = lst
            S["tpls"] = ok
            changed.append("tpls")
        if "jt" in d:
            lst = []
            for x in json.loads(d["jt"]):
                try:
                    lst.append({"id": str(x["id"])[:24], "name": str(x.get("name", ""))[:40] or "Template", "desc": str(x.get("desc", ""))[:120],
                                "every": max(0, int(x.get("every", 0))), "dur": max(0, int(x.get("dur", 0))), "unit": "s" if x.get("unit") == "s" else "m"})
                except (KeyError, TypeError, ValueError):
                    continue
            if not any(x["id"] == "none" for x in lst):
                lst.insert(0, store.DEFAULT["jt"][0])
            S["jt"] = lst
            changed.append("jt")
    if changed:
        store.publish(*dict.fromkeys(changed))
    return {"ok": True}


# ---------- file ----------
async def _save_upload(up: UploadFile) -> Path:
    tmp = config.TMP / store.nid("up")
    lim, n = config.MAX_UPLOAD_MB * 1024 * 1024, 0
    with tmp.open("wb") as out:
        while chunk := await up.read(1024 * 1024):
            n += len(chunk)
            if n > lim:
                out.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, f"{up.filename}: lebih dari {config.MAX_UPLOAD_MB} MB")
            out.write(chunk)
    return tmp


@app.post("/api/upload")
async def api_upload(req: Request, folder: str = Form("Inbox"), file: list[UploadFile] = File(...)):
    need(req)
    out, errs = [], []
    for up in file:
        try:
            tmp = await _save_upload(up)
            out.append(files.add_upload(up.filename or "file", tmp, folder.strip()[:40] or "Inbox")["id"])
        except (ValueError, HTTPException) as e:
            errs.append(getattr(e, "detail", None) or str(e))
    return {"ids": out, "errors": errs}


@app.get("/api/files/{fid}/raw")
def f_raw(req: Request, fid: str):
    need(req)
    f = fget(fid)
    return FileResponse(files.original(f), headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/files/{fid}/download")
def f_download(req: Request, fid: str):
    need(req)
    f = fget(fid)
    return FileResponse(files.original(f), filename=f["name"])


@app.get("/api/files/{fid}/page/{n}.png")
def f_page(req: Request, fid: str, n: int, w: int = 400):
    need(req)
    f = fget(fid)
    if f.get("st") != "ok":
        raise HTTPException(409, "Masih diproses")
    return FileResponse(files.page_png(fid, n, w), headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/files/delete")
async def f_delete(req: Request):
    need(req)
    ids = set(body_json(await req.body()).get("ids") or [])
    with store.LOCK:
        busy = {fid for j in store.S["queue"] for fid in (j.get("fids") or []) + [p["fid"] for p in j.get("parts", [])]}
        ids -= busy
        store.S["files"] = [f for f in store.S["files"] if f["id"] not in ids]
        store.S["shares"] = [s for s in store.S["shares"] if s["file"] not in ids]
    for fid in ids:
        files.delete(fid)
    store.publish("files", "shares")
    return {"deleted": len(ids), "busy": len(busy & set(ids))}


@app.get("/api/preview/resi")
def resi_preview(req: Request, fid: str, size: str = "100x150", crop: int = 1, rot: int = 1, scale: str = "fit",
                 pct: float = 100, ox: float = 0, oy: float = 0, page: int = 1):
    """Label abu-abu 203 dpi tanpa threshold; ketebalan diterapkan di browser dengan rumus yang sama (realtime)."""
    need(req)
    f = fget(fid)
    if f.get("st") != "ok":
        raise HTTPException(409, "Masih diproses")
    w, h = printing.tpl("resi", size)
    png = files.resi_preview_png(fid, w, h, {"crop": crop, "rot": rot, "scale": scale, "pct": pct, "ox": ox, "oy": oy}, page)
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=600"})


@app.post("/api/preview/sheets")
async def sheets_preview(req: Request):
    """Pratinjau lembar dokumen: disusun dengan fungsi yang SAMA seperti saat mencetak (printing.compose_part).
    Body: {fid, cfg, n (lembar ke-, mulai 0), w (lebar px)}. Balasan: PNG, header X-Sheets = jumlah lembar."""
    need(req)
    d = body_json(await req.body())
    f = fget(str(d.get("fid", "")))
    if f.get("st") != "ok":
        raise HTTPException(409, "Masih diproses")
    cfg = d.get("cfg") or {}
    n, wpx = max(0, int(d.get("n", 0))), max(120, min(1400, int(d.get("w", 700))))

    def work():
        doc, back = printing.compose_part({"fid": f["id"], "cfg": cfg})
        total = doc.page_count
        if not total:
            raise HTTPException(400, "Tidak ada halaman yang dipilih")
        pg = doc[min(n, total - 1)]
        k = wpx / pg.rect.width
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(k, k), alpha=False,
                            colorspace=pymupdf.csGRAY if cfg.get("color") == "gray" else pymupdf.csRGB)
        return pix.tobytes("png"), total, back

    png, total, back = await asyncio.to_thread(work)
    return Response(png, media_type="image/png", headers={"X-Sheets": str(total), "X-Back": str(back), "Cache-Control": "no-store"})


@app.post("/api/foto/export")
async def foto_export(req: Request):
    """Tata letak Foto jadi PDF ukuran kertas pas. save=1: disimpan ke folder Foto (tag foto); selain itu diunduh."""
    need(req)
    d = body_json(await req.body())
    c = d.get("cfg") or {}
    name = files.safe_name(str(d.get("name") or "foto").strip() or "foto")
    name = re.sub(r"\.pdf$", "", name, flags=re.I) + ".pdf"
    doc = await asyncio.to_thread(printing.compose_foto, [], c)
    data = doc.tobytes(garbage=3, deflate=True)
    if not d.get("save"):
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})
    tmp = config.TMP / store.nid("fx")
    tmp.write_bytes(data)
    f = files.add_upload(name, tmp, "Foto")
    with store.LOCK:
        f["tags"] = ["foto"]
        f["cfg"] = {"paper": c.get("paper", "A4"), "orient": c.get("orient", "p"), "scale": "100", "margin": "none", "pps": 1,
                    "quality": "high", "ptype": "glossy", "color": "color"}
    store.publish("files")
    return {"id": f["id"], "name": f["name"]}


@app.post("/api/hist/clear")
def hist_clear(req: Request):
    need(req)
    with store.LOCK:
        store.S["hist"] = []
    store.publish("hist")
    return {"ok": True}


# ---------- antrean ----------
@app.post("/api/jobs")
async def api_jobs(req: Request):
    need(req)
    jobs = body_json(await req.body()).get("jobs") or []
    added = []
    with store.LOCK:
        pids = {p["id"] for p in store.S["printers"]}
        for j in jobs[:20]:
            if j.get("printer") not in pids:
                raise HTTPException(400, "Pilih printer dulu (tambahkan di Pengaturan › Printer)")
            fids = [p.get("fid") for p in j.get("parts", [])] + list(j.get("fids") or [])
            for fid in fids:
                f = files.file_by_id(fid)
                if not f or f.get("st") != "ok":
                    raise HTTPException(400, "Ada file yang masih diproses atau sudah dihapus")
            r = j.get("rule") or {}
            job = {"id": store.nid("q"), "name": str(j.get("name", "Cetakan"))[:120], "printer": j["printer"], "kind": j.get("kind", "doc"),
                   "total": max(1, int(j.get("total", 1))), "done": 0, "status": "waiting", "cool": 0, "wait": 0,
                   "note": str(j.get("note", ""))[:300], "tpl": str(j.get("tpl", ""))[:40], "src": j.get("src") or None,
                   "rule": {"every": max(0, int(r.get("every") or 0)), "ps": max(0, int(r.get("ps") or 0))},
                   "parts": j.get("parts"), "items": j.get("items"), "copies": j.get("copies"), "fids": j.get("fids"),
                   "cfg": j.get("cfg"), "fcount": j.get("fcount"), "at": int(time.time() * 1000)}
            store.S["queue"].append(job)
            added.append(job["id"])
    store.publish("queue")
    return {"ids": added}


_SHEETS: dict = {}


@app.get("/api/queue/{jid}/sheet/{n}.png")
def q_sheet(req: Request, jid: str, n: int, w: int = 360):
    """Gambar lembar ke-n dari job (untuk animasi Antrean). Disusun dengan fungsi yang sama seperti saat mencetak."""
    need(req)
    j = next((x for x in store.S["queue"] + store.S["hist"] if x["id"] == jid), None)
    if not j:
        raise HTTPException(404)
    w = max(120, min(800, int(w)))
    key = (jid, n, w)
    if key in _SHEETS:
        return Response(_SHEETS[key], media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})
    p = printing.prn(j["printer"]) or {}
    if j.get("kind") == "resi" and p.get("kind") == "thermal":
        c = j.get("cfg") or {}
        items = printing.resi_items(j.get("fids") or [], c)
        if not items:
            raise HTTPException(404)
        fid, pg_no = items[min(n, len(items) - 1)]
        wmm, hmm = printing.tpl("resi", c.get("size", "100x150"))
        img = files.resi_image(fid, wmm, hmm, c, 120, pg_no).convert("L")
        b = io.BytesIO()
        img.save(b, "PNG")
        data = b.getvalue()
    else:
        if j.get("kind") == "doc":
            doc = printing.compose_doc(json.loads(json.dumps(j["parts"])))
        elif j.get("kind") == "foto":
            doc = printing.compose_foto(j.get("fids") or [], j.get("cfg") or {})
        else:
            doc = printing.compose_resi_a4(printing.resi_items(j.get("fids") or [], j.get("cfg") or {}))
        if not doc.page_count:
            raise HTTPException(404)
        pg = doc[min(n, doc.page_count - 1)]
        k = w / pg.rect.width
        gray = (j.get("cfg") or (j.get("parts") or [{}])[0].get("cfg") or {}).get("color") == "gray"
        data = pg.get_pixmap(matrix=pymupdf.Matrix(k, k), alpha=False, colorspace=pymupdf.csGRAY if gray else pymupdf.csRGB).tobytes("png")
    if len(_SHEETS) > 120:
        _SHEETS.clear()
    _SHEETS[key] = data
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/api/queue/{jid}/{act}")
async def q_act(req: Request, jid: str, act: str):
    need(req)
    d = body_json(await req.body())
    with store.LOCK:
        Q = store.S["queue"]
        j = next((x for x in Q if x["id"] == jid), None)
        if act == "again":
            h = next((x for x in store.S["hist"] if x["id"] == jid), None)
            if not h:
                raise HTTPException(404)
            n = json.loads(json.dumps(h))
            n.update(id=store.nid("q"), done=0, status="waiting", cool=0, err=None, at=int(time.time() * 1000))
            n.pop("hold", None)
            n.pop("flipped", None)
            Q.append(n)
        elif not j:
            raise HTTPException(404, "Job sudah tidak ada")
        elif act == "cancel":
            Q.remove(j)
        elif act == "skipcool":
            j["cool"] = 0
        elif act == "resume":
            j.pop("hold", None)
        elif act == "move":
            w = [x for x in Q if x["status"] != "printing"]
            if j in w:
                i = w.index(j)
                k = i + (1 if d.get("dir", 1) > 0 else -1)
                if 0 <= k < len(w):
                    w[i], w[k] = w[k], w[i]
                    store.S["queue"] = [x for x in Q if x["status"] == "printing"] + w
        else:
            raise HTTPException(404)
    store.publish("queue")
    return {"ok": True}


@app.post("/api/pause")
async def q_pause(req: Request):
    need(req)
    store.S["paused"] = bool(body_json(await req.body()).get("paused"))
    store.publish("paused", "queue")
    return {"ok": True}


# ---------- printer ----------
@app.post("/api/printers")
async def p_add(req: Request):
    need(req)
    d = body_json(await req.body())
    with store.LOCK:
        u = next((x for x in store.S["usbNew"] if x["id"] == d.get("usb")), None)
        if not u:
            raise HTTPException(404, "Printer sudah tidak terdeteksi, colok ulang kabelnya")
        if u.get("ok") is False:
            raise HTTPException(400, u.get("note") or "Printer ini belum didukung")
        kind = "thermal" if d.get("kind") == "thermal" else "inkjet"
        p = {"id": store.nid("p"), "name": str(d.get("name") or u["name"]).strip()[:40], "kind": kind, "usb": u["usb"],
             "scan": u.get("scan"), "on": False, "usbid": u.get("usbid"), "port": u.get("port"), "added": int(time.time() * 1000)}
        store.S["printers"].append(p)
        store.S["usbNew"] = [x for x in store.S["usbNew"] if x["id"] != u["id"]]
    store.publish("printers", "usbNew")
    return {"id": p["id"]}


@app.delete("/api/printers/{pid}")
def p_del(req: Request, pid: str):
    need(req)
    with store.LOCK:
        if any(j["printer"] == pid for j in store.S["queue"]):
            raise HTTPException(409, "Masih ada cetakan di antrean untuk printer ini")
        p = next((x for x in store.S["printers"] if x["id"] == pid), None)
        if not p:
            raise HTTPException(404)
        store.S["printers"].remove(p)
    if p.get("queue"):
        subprocess.run(["lpadmin", "-x", p["queue"]], capture_output=True)
    store.publish("printers")
    return {"ok": True}


@app.post("/api/printers/{pid}/test")
def p_test(req: Request, pid: str):
    need(req)
    p = printing.prn(pid)
    if not p:
        raise HTTPException(404)
    fid = _test_file(p)
    if p["kind"] == "thermal":
        t = store.S["tpls"]["resi"][0]
        job = {"name": "Halaman uji", "printer": pid, "kind": "resi", "fids": [fid], "total": 1, "cfg": {"size": t["id"], "crop": False, "rot": False, "scale": "fit", "dens": 60, "copies": 1}}
    else:
        job = {"name": "Halaman uji", "printer": pid, "kind": "doc", "total": 1,
               "parts": [{"fid": fid, "plist": [1], "sheets": 1, "name": "Halaman uji", "cfg": {"paper": "A4", "copies": 1, "pps": 1, "margin": "none", "scale": "100", "orient": "p", "color": "color"}}]}
    with store.LOCK:
        store.S["queue"].append({**job, "id": store.nid("q"), "done": 0, "status": "waiting", "cool": 0, "wait": 0, "note": "Halaman uji", "rule": {"every": 0, "ps": 0}})
    store.publish("queue")
    return {"ok": True}


def _test_file(p) -> str:
    """PDF halaman uji per printer (info printer + warna + garis + penggaris). Dibuat ulang tiap kali supaya infonya terkini."""
    from . import testpage
    fid = "test" + re.sub(r"\W", "", p["id"])
    if p["kind"] == "thermal":
        w, h = printing.tpl("resi", store.S["tpls"]["resi"][0]["id"])
        doc = testpage.label_page(p, w, h)
    else:
        doc = testpage.ink_page(p)
    files.fdir(fid).mkdir(parents=True, exist_ok=True)
    doc.save(files.pdf_path(fid))
    shutil.rmtree(files.fdir(fid) / "cache", ignore_errors=True)
    with store.LOCK:
        if not files.file_by_id(fid):
            store.S["files"].append({"id": fid, "name": f"Halaman uji {p['name']}.pdf", "kind": "doc", "pages": 1, "bytes": 1, "size": "1 KB",
                                     "folder": "Inbox", "tags": [], "ts": 0, "st": "ok", "hidden": True})
    return fid


@app.get("/api/printers/{pid}/testpage.png")
def p_testpage(req: Request, pid: str, w: int = 600):
    need(req)
    p = printing.prn(pid)
    if not p:
        raise HTTPException(404)
    fid = _test_file(p)
    return FileResponse(files.page_png(fid, 1, max(200, min(1200, w))), headers={"Cache-Control": "no-store"})


@app.post("/api/printers/{pid}/check")
async def p_check(req: Request, pid: str):
    need(req)
    p = printing.prn(pid)
    if not p:
        raise HTTPException(404)
    msg = await asyncio.to_thread(usb.check, p)
    store.publish("printers")
    return {"ok": p.get("on"), "msg": msg}


# ---------- share & QR ----------
@app.post("/api/shares")
async def s_new(req: Request):
    need(req)
    fid = body_json(await req.body()).get("file")
    fget(fid)
    with store.LOCK:
        s = next((x for x in store.S["shares"] if x["file"] == fid), None)
        if not s:
            s = {"id": store.nid("s"), "file": fid, "tok": store.new_code(), "exp": 24, "dl": True, "on": True, "at": int(time.time() * 1000), "views": 0}
            store.S["shares"].insert(0, s)
    store.publish("shares")
    return s


@app.post("/api/shares/{sid_}/regen")
def s_regen(req: Request, sid_: str):
    need(req)
    with store.LOCK:
        s = next((x for x in store.S["shares"] if x["id"] == sid_), None)
        if not s:
            raise HTTPException(404)
        s["tok"], s["at"] = store.new_code(), int(time.time() * 1000)
    store.publish("shares")
    return s


@app.post("/api/shares/{sid_}/delete")
def s_del(req: Request, sid_: str):
    need(req)
    with store.LOCK:
        store.S["shares"] = [s for s in store.S["shares"] if s["id"] != sid_]
    store.publish("shares")
    return {"ok": True}


@app.get("/api/qr.svg")
def qr_svg(req: Request, d: str = ""):
    need(req)
    import segno
    buf = io.BytesIO()
    segno.make(d[:500] or " ", error="m").save(buf, kind="svg", scale=8, border=2, xmldecl=False)
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/api/qr/new")
async def qr_new(req: Request):
    need(req)
    folder = str(body_json(await req.body()).get("folder") or "Inbox")[:40]
    with store.LOCK:
        store.S["qr"] = {"code": store.new_code(), "exp": time.time() + 900, "folder": folder}
    store.save()
    return store.S["qr"]


# ---------- akun ----------
@app.post("/api/account")
def account(req: Request):
    """Akun hanya diatur lewat environment (ADMIN_USER / ADMIN_PASSWORD) di CasaOS."""
    need(req)
    raise HTTPException(410, "Username dan password diatur lewat environment CasaOS (ADMIN_USER, ADMIN_PASSWORD)")

# ---------- scan ----------
SCANS = config.TMP / "scan"
SCANS.mkdir(exist_ok=True)


def _ram_mb() -> int:
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1048576)
    except (ValueError, OSError, AttributeError):
        return 4096

# 1200 dpi warna A4 = ±140 juta piksel (±400 MB di RAM). Mini PC RAM < 2 GB dibatasi 600 dpi supaya container tidak mati.
SCAN_CAP = 1200 if _ram_mb() >= 1900 else 600

SCAN_SIZE = {"A4": (210, 297), "Letter": (216, 279), "A5": (148, 210), "B5": (176, 250)}


def _fake_scan(out, dpi, mode, size):
    """Uji lokal tanpa scanner: buat gambar mirip hasil scan (tidak dipakai di server asli)."""
    from PIL import Image, ImageDraw
    w, h = SCAN_SIZE.get(size, (210, 297))
    W, H = int(w / 25.4 * dpi), int(h / 25.4 * dpi)
    img = Image.new("RGB", (W, H), (246, 245, 240))
    d = ImageDraw.Draw(img)
    k = dpi / 100
    d.rectangle((int(12 * k), int(12 * k), int(W - 12 * k), int(40 * k)), fill=(40, 70, 160))
    for i in range(int((H - 70 * k) / (12 * k))):
        y = int(60 * k + i * 12 * k)
        d.rectangle((int(12 * k), y, int(12 * k + (W - 24 * k) * (0.55 + (i * 37 % 40) / 100)), y + int(4 * k)), fill=(70, 70, 70))
    if mode != "Color":
        img = img.convert("L")
        if mode == "Lineart":
            img = img.point(lambda v: 255 if v > 150 else 0).convert("1")
    img.save(out)


@app.post("/api/scan")
async def scan(req: Request):
    need(req)
    d = body_json(await req.body())
    try:
        dpi = int(d.get("dpi", 200))
    except (TypeError, ValueError):
        dpi = 200
    if dpi not in (75, 100, 150, 200, 240, 300, 400, 600, 1200):
        dpi = 200
    dpi = min(dpi, SCAN_CAP)
    mode = {"gray": "Gray", "bw": "Lineart"}.get(d.get("type"), "Color")
    size = d.get("size") if d.get("size") in SCAN_SIZE else "A4"
    tok = store.nid("sc")
    out = SCANS / f"{tok}.png"
    if printing.FAKE:
        await asyncio.sleep(1.5 if dpi <= 100 else 3)
        await asyncio.to_thread(_fake_scan, out, dpi, mode, size)
        return {"tok": tok, "url": f"/api/scan/{tok}.png", "w": SCAN_SIZE[size][0], "h": SCAN_SIZE[size][1]}
    dev = await asyncio.to_thread(usb.scanner_device)
    if not dev:
        raise HTTPException(503, "Scanner belum siap. Pastikan printer Epson tersambung dan driver scan sudah terpasang.")
    ok = await asyncio.to_thread(usb.scanner_dpis, dev)
    if ok and dpi not in ok:  # pakai resolusi terdekat yang didukung scanner
        dpi = min(ok, key=lambda x: abs(x - dpi))
    w, h = SCAN_SIZE[size]
    cmd = ["scanimage", "-d", dev, "--format=png", f"--resolution={dpi}", f"--mode={mode}", "-x", str(w), "-y", str(h), "-o", str(out)]
    r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=600 if dpi >= 1200 else 240)
    if (r.returncode or not out.exists()) and "-x" in cmd:  # sebagian backend tidak menerima -x/-y: ulangi tanpa ukuran
        cmd = [c for c in cmd if c not in ("-x", "-y", str(w), str(h))]
        r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=600 if dpi >= 1200 else 240)
    if r.returncode or not out.exists():
        raise HTTPException(500, "Scan gagal: " + (r.stderr or "").strip()[-160:])
    return {"tok": tok, "url": f"/api/scan/{tok}.png", "w": w, "h": h}

@app.get("/api/scan/info")
async def scan_info(req: Request):
    """Resolusi yang didukung scanner (kosong = pakai daftar bawaan di browser)."""
    need(req)
    if printing.FAKE:
        return {"dev": "fake", "dpis": [75, 100, 150, 200, 240, 300, 400, 600, 1200], "cap": SCAN_CAP}
    dev = await asyncio.to_thread(usb.scanner_device)
    return {"dev": dev, "dpis": (await asyncio.to_thread(usb.scanner_dpis, dev)) if dev else [], "cap": SCAN_CAP}

@app.get("/api/scan/{tok}.png")
def scan_img(req: Request, tok: str):
    need(req)
    p = SCANS / f"{re.sub(r'[^a-z0-9]', '', tok)}.png"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.post("/api/scan/save")
async def scan_save(req: Request):
    """Gabungkan halaman scan. Body: pages=[{tok, rot}], fmt (PDF/JPG/PNG), name, bright, contrast, save (0 = unduh saja)."""
    need(req)
    d = body_json(await req.body())
    from PIL import Image, ImageEnhance
    imgs = []
    for pg in d.get("pages") or []:
        t, rot = (pg.get("tok"), int(pg.get("rot") or 0)) if isinstance(pg, dict) else (pg, int(d.get("rot") or 0))
        p = SCANS / f"{re.sub(r'[^a-z0-9]', '', str(t))}.png"
        if not p.exists():
            continue
        img = Image.open(p).convert("RGB")
        if rot % 360:
            img = img.rotate(-(rot % 360), expand=True)
        b, c = float(d.get("bright", 0) or 0), float(d.get("contrast", 0) or 0)
        if b:
            img = ImageEnhance.Brightness(img).enhance(1 + b / 100)
        if c:
            img = ImageEnhance.Contrast(img).enhance(1 + c / 100)
        imgs.append(img)
    if not imgs:
        raise HTTPException(400, "Belum ada halaman yang discan")
    fmt = str(d.get("fmt", "PDF")).upper()
    fmt = "jpg" if fmt in ("JPEG", "JPG") else "png" if fmt == "PNG" else "pdf"
    base = files.safe_name(str(d.get("name") or "scan").strip() or "scan")
    dpi = int(d.get("dpi", 200))
    outs = []
    if fmt == "pdf":
        tmp = config.TMP / store.nid("sv")
        imgs[0].save(tmp, "PDF", resolution=dpi, save_all=True, append_images=imgs[1:])
        outs.append((base + ".pdf", tmp))
    else:
        for i, img in enumerate(imgs):
            tmp = config.TMP / store.nid("sv")
            img.save(tmp, "JPEG" if fmt == "jpg" else "PNG", **({"quality": 92} if fmt == "jpg" else {}))
            outs.append((base + (f"_{i + 1}" if len(imgs) > 1 else "") + "." + fmt, tmp))
    if not d.get("save", 1):
        if len(outs) == 1:
            n, t = outs[0]
            data = t.read_bytes()
            t.unlink(missing_ok=True)
            return Response(data, media_type="application/pdf" if fmt == "pdf" else f"image/{'jpeg' if fmt == 'jpg' else 'png'}",
                            headers={"Content-Disposition": f'attachment; filename="{n}"'})
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n, t in outs:
                z.write(t, n)
                t.unlink(missing_ok=True)
        return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{base}.zip"'})
    ids = []
    for n, t in outs:
        f = files.add_upload(n, t, "Hasil scan")
        with store.LOCK:
            f["tags"] = ["hasil-scan"]
        ids.append(f["id"])
    store.publish("files")
    return {"id": ids[0], "ids": ids}

# ---------- halaman publik: /{kode} ----------
PUB_CSS = """<style>body{font-family:Inter,system-ui,sans-serif;margin:0;background:#eef0f4;color:#1b1f27}main{max-width:760px;margin:0 auto;padding:28px 16px 60px}
h1{font-size:22px;margin:0 0 4px}.m{color:#5e6573;font-size:14px}.card{background:#fff;border:1px solid #dde1e8;border-radius:16px;padding:20px;margin-top:16px}
.pg{display:grid;gap:18px}.pg figure{margin:0}.pg img{width:100%;height:auto;border-radius:6px;box-shadow:0 2px 10px rgba(0,0,0,.12);background:#fff}.pg figcaption{text-align:center;font-size:12px;color:#8a909c;margin-top:6px}
.b{display:inline-flex;align-items:center;gap:8px;background:#2f5bea;color:#fff;border:0;border-radius:11px;padding:12px 18px;font-weight:600;text-decoration:none;font-size:15px;cursor:pointer}
@media(prefers-color-scheme:dark){body{background:#0f1115;color:#e8ebf2}.card{background:#171a21;border-color:#262b35}.m{color:#98a0ae}}</style>"""


def _page(title, body, code=200):
    return HTMLResponse(f'<!doctype html><html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        f'<meta name="robots" content="noindex"><title>{html.escape(title)}</title>{PUB_CSS}</head><body><main>{body}</main></body></html>', code)


def _404():
    return _page("Link tidak ditemukan", '<div class="card" style="text-align:center;padding:48px 20px"><div style="font-size:54px;font-weight:800">404</div>'
                 '<h1>Link tidak ditemukan</h1><p class="m">Link ini salah, sudah kedaluwarsa, atau sudah dimatikan pemiliknya.</p></div>', 404)


def _share(code):
    s = next((x for x in store.S["shares"] if x["tok"] == code), None)
    if not s or not s["on"] or (s.get("exp") and s["at"] / 1000 + s["exp"] * 3600 < time.time()):
        return None
    f = files.file_by_id(s["file"])
    return (s, f) if f and f.get("st") == "ok" else None


@app.get("/{code}")
def public(code: str):
    if not CODE_RE.match(code):
        return _404()
    q = store.S["qr"]
    if code == q.get("code") and q.get("exp", 0) > time.time():
        page = (Path(__file__).parent / "static" / "kirim.html").read_text("utf-8")
        info = json.dumps({"folder": q.get("folder", "Inbox"), "maxmb": config.MAX_UPLOAD_MB, "exts": files.ALLOWED_EXT}).replace("<", "\\u003c")
        return HTMLResponse(page.replace("<script>", f"<script>window.CETAKIN_KIRIM={info};</script><script>", 1),
                            headers={"Cache-Control": "no-store"})
    sf = _share(code)
    if not sf:
        return _404()
    s, f = sf
    with store.LOCK:
        s["views"] = s.get("views", 0) + 1
    store.publish("shares")
    n = f.get("pages") or 1
    if f.get("kind") != "photo":  # jumlah halaman pasti dari PDF hasil konversi (semua halaman ditampilkan, tidak dipotong)
        try:
            with pymupdf.open(files.pdf_path(f["id"])) as d:
                n = d.page_count or n
        except Exception:  # noqa: BLE001
            pass
    # gambar halaman dimuat bertahap saat digulir (dokumen ratusan halaman tetap ringan di HP)
    imgs = "".join(f'<figure><img loading="lazy" decoding="async" alt="Halaman {i}" src="/{code}/page/{i}.png" width="900" height="1273" '
                   f'onload="this.removeAttribute(\'height\')"><figcaption>{i} / {n}</figcaption></figure>' for i in range(1, n + 1))
    more = ""
    dl = f'<a class="b" href="/{code}/download">Unduh file</a>' if s.get("dl") else ""
    return _page(f["name"], f'<h1>{html.escape(f["name"])}</h1><p class="m">Dibagikan lewat CetakIn · {f.get("pages") or 1} halaman · {f.get("size","")}</p>'
                 f'<div style="margin-top:14px">{dl}</div><div class="card pg">{imgs}{more}</div>')


@app.get("/{code}/page/{n}.png")
def public_page(code: str, n: int):
    sf = _share(code) if CODE_RE.match(code) else None
    if not sf:
        raise HTTPException(404)
    if n < 1:
        raise HTTPException(404)
    if sf[1].get("kind") != "photo":
        with pymupdf.open(files.pdf_path(sf[1]["id"])) as d:
            if n > d.page_count:
                raise HTTPException(404)
    elif n > 1:
        raise HTTPException(404)
    return FileResponse(files.page_png(sf[1]["id"], n, 900), headers={"Cache-Control": "public, max-age=3600"})


@app.get("/{code}/download")
def public_dl(code: str):
    sf = _share(code) if CODE_RE.match(code) else None
    if not sf or not sf[0].get("dl"):
        return _404()
    return FileResponse(files.original(sf[1]), filename=sf[1]["name"])


@app.post("/{code}/upload")
async def public_upload(code: str, file: list[UploadFile] = File(...)):
    q = store.S["qr"]
    if not CODE_RE.match(code) or code != q.get("code") or q.get("exp", 0) < time.time():
        raise HTTPException(404, "Link upload sudah tidak berlaku")
    out, errs = [], []
    for up in file[:20]:
        try:
            tmp = await _save_upload(up)
            out.append(files.add_upload(up.filename or "file", tmp, q.get("folder", "Inbox"))["id"])
        except (ValueError, HTTPException) as e:
            errs.append(getattr(e, "detail", None) or str(e))
    if out:
        store.toast(f"{len(out)} file masuk lewat QR", "ok")
    return {"ids": out, "errors": errs}
