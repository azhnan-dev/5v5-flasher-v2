#!/usr/bin/env bash
# 5v5 FLASHER untuk Linux - satu perintah untuk membuka jendela aplikasi.
# Cara pakai:  ./toolflash.sh
set -e
cd "$(dirname "$0")"

if ! command -v cargo >/dev/null 2>&1; then
    echo "Rust/cargo belum terpasang. Pasang Rust lalu jalankan lagi." >&2
    exit 1
fi

if [ ! -x target/release/toolflash ]; then
    echo "Membangun aplikasi untuk pertama kalinya..."
    cargo build --release --offline
fi

exec ./target/release/toolflash "$@"
