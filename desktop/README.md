# 5v5 Flasher Desktop

Aplikasi desktop lokal (Electron + React) dengan backend Python (FastAPI) untuk manajemen flashing ONT Huawei, termasuk mode batch dan histori.

## Prasyarat
- Python 3.8+
- Node.js + npm
- PC/laptop satu jaringan (LAN) dengan modem (`192.168.18.x` / `192.168.100.x`)

## Menjalankan (dev)

### 1. Backend
```bash
cd desktop/backend
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows (PowerShell)
# .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8765 --reload
```

### 2. Frontend / Electron
```bash
cd desktop/app
npm install
npm run dev
```

Buka UI dev (Vite) dan/atau jalankan Electron sesuai script. Backend harus aktif di `http://127.0.0.1:8765`.

## Catatan
- Backend hanya bind ke `127.0.0.1` (lokal).
- Histori disimpan di SQLite dan tetap kompatibel dengan `backup/batch_log.csv` serta folder `backup/<SERIAL>/`.
- Gunakan **dry-run** untuk uji aman (hanya login + backup).
