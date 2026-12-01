# ---------- Driver Epson L3210 / L3200 / L1210 / L1250 (epson-inkjet-printer-202101w) ----------
# Epson hanya merilis driver ini untuk PC x86_64. Filter-nya dibangun di tahap amd64 ini,
# lalu dijalankan lewat emulator (qemu) kalau mini PC memakai ARM (Orange Pi, Raspberry Pi, dll.).
FROM --platform=linux/amd64 debian:bookworm-slim AS epson
ARG EPSON_URLS="https://download3.ebz.epson.net/dsc/f/03/00/15/15/02/f5cba2761f2f501363cdbf7e1b9b9879b0715aa5/epson-inkjet-printer-202101w-1.0.2-1.src.rpm https://web.archive.org/web/20250609030209if_/https://download3.ebz.epson.net/dsc/f/03/00/15/15/02/f5cba2761f2f501363cdbf7e1b9b9879b0715aa5/epson-inkjet-printer-202101w-1.0.2-1.src.rpm"
ARG EPSON_SHA256=9f415fdb07e13ebb98873007d06ae1a58a6475d890deb918ba4bd9c9182b9f9e
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl rpm2cpio cpio file \
       build-essential autoconf automake libtool libcups2-dev libcupsimage2-dev libjpeg-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN set -e; ok=; for u in $EPSON_URLS; do \
      if curl -fsSL --retry 3 -o drv.src.rpm "$u" && echo "$EPSON_SHA256  drv.src.rpm" | sha256sum -c -; then ok=1; break; fi; \
    done; [ -n "$ok" ] || { echo "Gagal mengunduh driver Epson"; exit 1; }; \
    rpm2cpio drv.src.rpm | cpio -idm --quiet; \
    tar -xzf epson-inkjet-printer-202101w-1.0.2.tar.gz; tar -xzf epson-inkjet-printer-filter-1.0.2.tar.gz
RUN set -e; cd epson-inkjet-printer-filter-1.0.2; chmod +x configure; \
    (autoreconf -fi >/dev/null 2>&1 || true); \
    ./configure --prefix=/opt/epson-inkjet-printer-202101w LDFLAGS="-Wl,--no-as-needed" >/dev/null; \
    make -j"$(nproc)" >/dev/null; \
    F=$(find . -type f -name epson_inkjet_printer_filter -perm -u+x ! -path '*/.libs/*' | head -n1); \
    [ -n "$F" ] || F=$(find . -type f -name epson_inkjet_printer_filter | head -n1); \
    mkdir -p /x86root/bin; cp "$F" /x86root/bin/epson_inkjet_printer_filter
# Paket driver: library Epson, resource, PPD (menunjuk ke filter pembungkus)
RUN set -e; D=/opt/epson-inkjet-printer-202101w; mkdir -p $D /ppd; \
    cd epson-inkjet-printer-202101w-1.0.2; cp -a lib64 resource watermark $D/; \
    for p in ppds/*; do \
      if echo "$p" | grep -q '\.gz$'; then gzip -dc "$p" > "/ppd/$(basename "$p" .gz)"; else cp "$p" /ppd/; fi; \
    done; \
    sed -i -E 's#[^ "]*epson_inkjet_printer_filter#epson-202101w#' /ppd/*; \
    ln -sf libEpson_202101w.so.1.0.2 $D/lib64/libEpson_202101w.so 2>/dev/null || true
# Kumpulkan library x86_64 yang dibutuhkan filter + driver
RUN set -e; for b in /x86root/bin/epson_inkjet_printer_filter /opt/epson-inkjet-printer-202101w/lib64/*.so*; do \
      LD_LIBRARY_PATH=/opt/epson-inkjet-printer-202101w/lib64 ldd "$b" 2>/dev/null | grep -o '/[^ ]*' || true; \
    done | sort -u | while read -r l; do [ -f "$l" ] && cp -L --parents "$l" /x86root/ || true; done; \
    cp -L --parents /lib64/ld-linux-x86-64.so.2 /x86root/; ls -R /x86root | head -n 50

# ---------- Aplikasi ----------
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    TZ=Asia/Jakarta

# LibreOffice (Word/Excel/PowerPoint -> PDF), CUPS + driver printer, libusb (printer label),
# SANE (scanner), qemu (menjalankan driver Epson x86_64 di mini PC ARM), font umum.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libreoffice-writer libreoffice-calc libreoffice-impress \
       fonts-dejavu-core fonts-liberation2 fonts-crosextra-carlito fonts-crosextra-caladea \
       cups cups-client cups-bsd cups-filters ghostscript poppler-utils \
       printer-driver-escpr printer-driver-gutenprint \
       libusb-1.0-0 sane-utils tzdata \
    && if [ "$(dpkg --print-architecture)" != "amd64" ]; then apt-get install -y --no-install-recommends qemu-user-static; fi \
    && rm -rf /var/lib/apt/lists/*

COPY --from=epson /x86root /opt/x86root
COPY --from=epson /opt/epson-inkjet-printer-202101w /opt/epson-inkjet-printer-202101w
COPY --from=epson /ppd /usr/share/ppd/epson-202101w
COPY docker/epson-202101w /usr/lib/cups/filter/epson-202101w
RUN chmod 755 /usr/lib/cups/filter/epson-202101w && chown root:root /usr/lib/cups/filter/epson-202101w

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8095
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8095/healthz',timeout=4)" || exit 1

ENTRYPOINT ["/entrypoint.sh"]
