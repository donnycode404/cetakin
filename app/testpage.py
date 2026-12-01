"""Halaman uji printer: info printer, warna, abu-abu, ketajaman garis, ukuran teks, penggaris skala.
Dibuat sebagai PDF supaya pratinjau dan hasil cetak sama persis."""
import time

import pymupdf

MM = 72 / 25.4


def _txt(pg, x, y, s, size=8, bold=False, color=(0, 0, 0)):
    pg.insert_text((x * MM, y * MM), s, fontsize=size, fontname="hebo" if bold else "helv", color=color)


def _rect(pg, x, y, w, h, fill=None, stroke=None, width=0.3):
    pg.draw_rect(pymupdf.Rect(x * MM, y * MM, (x + w) * MM, (y + h) * MM), color=stroke, fill=fill, width=width)


def _hex(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def ink_page(p: dict) -> pymupdf.Document:
    d = pymupdf.open()
    pg = d.new_page(width=210 * MM, height=297 * MM)
    blue = (0.18, 0.36, 0.92)
    pg.draw_rect(pymupdf.Rect(5 * MM, 5 * MM, 205 * MM, 292 * MM), color=blue, width=0.6, dashes="[3 2] 0")
    _txt(pg, 7, 9, "garis batas 5 mm dari tepi kertas", 6, color=blue)
    _txt(pg, 15, 22, "Halaman Uji CetakIn", 20, True)
    _txt(pg, 15, 29, "Dicetak " + time.strftime("%d-%m-%Y %H.%M"), 9, color=(0.35, 0.35, 0.35))
    # penggaris 18 cm
    for i in range(181):
        ln = 4 if i % 10 == 0 else 2.5 if i % 5 == 0 else 1.3
        pg.draw_line(((15 + i) * MM, 36 * MM), ((15 + i) * MM, (36 + ln) * MM), width=0.3)
        if i % 10 == 0:
            _txt(pg, 14.3 + i, 44, str(i // 10), 6)
    _txt(pg, 15, 48.5, "cm · cek skala: penggaris harus pas 18 cm bila diukur", 7)
    info = [("Nama printer", p.get("name", "")), ("Jenis", "Label thermal" if p.get("kind") == "thermal" else "Printer biasa (inkjet/laser)"),
            ("ID USB", p.get("usbid") or "-"), ("Port", p.get("port") or "-"), ("Driver", p.get("model") or "dipilih otomatis oleh CUPS"),
            ("Antrean CUPS", p.get("queue") or "-"), ("Kertas uji", "A4 · 210 × 297 mm · potret"),
            ("Kemampuan", " · ".join(x for x in ["warna", "scan" if p.get("scan") else "", "bolak-balik manual"] if x))]
    y = 58
    _txt(pg, 15, y, "Informasi printer", 11, True)
    y += 3
    for i, (a, b) in enumerate(info):
        if i % 2 == 0:
            _rect(pg, 15, y, 180, 6.5, fill=(0.945, 0.953, 0.973))
        _txt(pg, 18, y + 4.6, a, 8, color=(0.35, 0.35, 0.35))
        _txt(pg, 62, y + 4.6, str(b)[:80], 8, True)
        y += 6.5
    y += 9
    _txt(pg, 15, y, "Warna dasar (100% dan 50%)", 11, True)
    y += 3
    for i, (n, h) in enumerate([("Cyan", "#00a0e9"), ("Magenta", "#e4007f"), ("Yellow", "#fff100"), ("Black", "#000000"), ("Merah", "#e60012"), ("Hijau", "#009944"), ("Biru", "#1d2088")]):
        x = 15 + i * 25.7
        c = _hex(h)
        _rect(pg, x, y, 23, 14, fill=c)
        _rect(pg, x, y + 15, 23, 7, fill=tuple(1 - (1 - v) * 0.5 for v in c))
        _txt(pg, x, y + 26, n, 7, True)
    y += 33
    _txt(pg, 15, y, "Skala abu-abu (0-100%)", 11, True)
    y += 3
    for i in range(11):
        v = 1 - i / 10
        _rect(pg, 15 + i * 16.3, y, 16.3, 10, fill=(v, v, v))
        _txt(pg, 17 + i * 16.3, y + 6.5, f"{i * 10}%", 6, color=(1, 1, 1) if i > 5 else (0, 0, 0))
    _rect(pg, 15, y, 179.3, 10, stroke=(0.6, 0.6, 0.6), width=0.2)
    y += 14
    for k in range(180):  # pelangi
        t = k / 180 * 6
        seg, f = int(t), t - int(t)
        cols = [(1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1), (1, 0, 1), (1, 0, 0)]
        a, b = cols[seg], cols[min(seg + 1, 6)]
        _rect(pg, 15 + k, y, 1.05, 8, fill=tuple(a[j] + (b[j] - a[j]) * f for j in range(3)))
    y += 17
    _txt(pg, 15, y, "Ketajaman garis", 11, True)
    y += 4
    for i, w in enumerate([0.1, 0.2, 0.3, 0.5, 1.0]):
        pg.draw_line((15 * MM, (y + i * 5) * MM), (95 * MM, (y + i * 5) * MM), width=w * MM)
        _txt(pg, 98, y + i * 5 + 1, f"{w} mm", 7)
    for i in range(30):
        pg.draw_line(((130 + i * 2) * MM, (y - 2) * MM), ((130 + i * 2) * MM, (y + 22) * MM), width=0.12 * MM)
    _txt(pg, 130, y + 26, "garis rapat: harus terpisah jelas", 7)
    y += 34
    _txt(pg, 15, y, "Ukuran teks", 11, True)
    for pt in (6, 7, 9, 11, 14):
        y += pt * 0.42 + 2
        _txt(pg, 15, y, f"{pt} pt · Aa Bb Cc 0123456789 - Teks uji CetakIn", pt)
    y += 10
    _rect(pg, 15, y, 180, 15, fill=(0.992, 0.953, 0.863))
    _txt(pg, 18, y + 6, "Kalau ada warna hilang atau bergaris, jalankan pembersihan head dari menu printer.", 8, color=(0.48, 0.32, 0))
    _txt(pg, 18, y + 11, "Kalau penggaris tidak pas 18 cm, skala cetak bergeser.", 8, color=(0.48, 0.32, 0))
    return d


def label_page(p: dict, w: float, h: float) -> pymupdf.Document:
    d = pymupdf.open()
    pg = d.new_page(width=w * MM, height=h * MM)
    s = min(1, w / 100)
    _rect(pg, 1.5, 1.5, w - 3, h - 3, stroke=(0, 0, 0), width=0.5 * MM)
    _txt(pg, 5, 12 * s + 2, "TES LABEL", 16 * s, True)
    y = 18 * s + 2
    for a, b in [("Printer", p.get("name", "")), ("ID USB", p.get("usbid") or "-"), ("Label", f"{w:g} x {h:g} mm"), ("Bahasa", "TSPL (langsung)"),
                 ("Waktu", time.strftime("%d-%m-%Y %H.%M"))]:
        _txt(pg, 5, y, a, 8 * s, True)
        _txt(pg, 5 + 22 * s, y, str(b)[:34], 8 * s)
        y += 4.5 * s
    y += 2
    _txt(pg, 5, y, "Gradasi ketebalan", 8 * s, True)
    y += 2
    for i in range(5):
        v = 1 - i * 0.24
        _rect(pg, 5 + i * (w - 10) / 5, y, (w - 10) / 5, 8 * s, fill=(v, v, v))
    _rect(pg, 5, y, w - 10, 8 * s, stroke=(0, 0, 0), width=0.3)
    y += 12 * s
    if h - y > 30:  # barcode sederhana
        import random
        r = random.Random(7)
        x = 5
        while x < w * 0.6:
            bw = 0.3 + r.random() * 0.8
            if r.random() > 0.45:
                _rect(pg, x, y, bw, 14 * s, fill=(0, 0, 0))
            x += bw + 0.25
        y += 18 * s
    for i in range(int(w - 10) + 1):
        ln = 3 if i % 10 == 0 else 2 if i % 5 == 0 else 1
        pg.draw_line(((5 + i) * MM, (h - 4) * MM), ((5 + i) * MM, (h - 4 - ln) * MM), width=0.2 * MM)
    _txt(pg, w - 11, h - 8, "mm", 6)
    _txt(pg, 5, min(h - 10, y + 4), "arah keluar label ->", 7 * s, True)
    return d
