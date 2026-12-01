#!/bin/sh
# 1) Pasang driver tambahan dari /data/drivers (mis. driver Epson L3210 & Epson Scan 2)
# 2) Jalankan layanan cetak (CUPS) di dalam container
# 3) Jalankan CetakIn
set -e
DRV="$DATA_DIR/drivers"
mkdir -p "$DRV" /run/cups

if ls "$DRV"/*.deb >/dev/null 2>&1; then
  for f in "$DRV"/*.deb; do
    if dpkg -i --force-depends "$f" >/dev/null 2>&1; then echo "Driver dipasang: $(basename "$f")"; else echo "Gagal memasang: $(basename "$f")"; fi
  done
  # driver Epson memasang PPD & filter di /opt, daftarkan ke CUPS
  for d in /opt/epson-*/ppds /opt/epson-*/ppd; do
    [ -d "$d" ] && mkdir -p /usr/share/ppd/epson-extra && cp -rn "$d"/. /usr/share/ppd/epson-extra/ 2>/dev/null || true
  done
  for flt in /opt/epson-*/cups/lib/filter/*; do
    [ -f "$flt" ] && ln -sf "$flt" /usr/lib/cups/filter/ || true
  done
fi

cupsd >/dev/null 2>&1 || echo "Peringatan: layanan cetak (CUPS) gagal berjalan"

exec uvicorn app.main:app --host 0.0.0.0 --port 8095 --workers 1 \
  --proxy-headers --forwarded-allow-ips="*" --log-level warning
