import os
import sys

# desktop/backend/paths.py
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
DESKTOP_DIR = os.path.dirname(BACKEND_DIR)
REPO_ROOT = os.path.dirname(DESKTOP_DIR)
FLASHER_DIR = os.path.join(REPO_ROOT, "flasher")
BACKUP_ROOT = os.path.join(REPO_ROOT, "backup")
DB_PATH = os.path.join(BACKUP_ROOT, "history.db")
CSV_PATH = os.path.join(BACKUP_ROOT, "batch_log.csv")

# Ensure flasher modules are importable (steps.*, etc.)
if FLASHER_DIR not in sys.path:
    sys.path.insert(0, FLASHER_DIR)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

DEFAULT_HOSTS = ["192.168.18.1", "192.168.100.1"]
MODEM_SUBNETS = ("192.168.18.", "192.168.100.")

def ensure_dirs():
    os.makedirs(BACKUP_ROOT, exist_ok=True)
