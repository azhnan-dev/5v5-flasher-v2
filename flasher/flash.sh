#!/usr/bin/env bash
# 5v5 FLASHER - satu perintah untuk MODE STATION.
# Tinggal jalankan:  ./flash.sh
# Colok modem -> proses otomatis -> cabut -> colok modem berikutnya.
# Tekan Ctrl+C untuk berhenti.
set -e
cd "$(dirname "$0")"

# Pilih python3 (Termux/Linux). Fallback ke python kalau python3 tidak ada.
if command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    PY=python
fi

echo
echo " =========================================================="
echo "  5v5 FLASHER  -  STATION MODE"
echo "  Colok modem -> proses otomatis -> cabut -> colok lagi"
echo "  Tekan Ctrl+C kapan saja untuk berhenti."
echo " =========================================================="
echo

exec "$PY" flasher.py batch "$@"
