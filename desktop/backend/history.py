import csv
import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from .paths import DB_PATH, CSV_PATH, BACKUP_ROOT, ensure_dirs

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  type TEXT,
  action TEXT,
  status TEXT,
  params TEXT,
  created_at TEXT,
  started_at TEXT,
  finished_at TEXT,
  summary TEXT,
  error TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  job_id TEXT,
  idx INTEGER,
  time TEXT,
  host TEXT,
  serial TEXT,
  serial_short TEXT,
  model TEXT,
  software TEXT,
  software_after_flash TEXT,
  software_final TEXT,
  mac TEXT,
  upport_mode TEXT,
  status TEXT,
  note TEXT,
  flash_resp TEXT,
  firmware_used TEXT,
  backup_path TEXT,
  raw TEXT,
  FOREIGN KEY(job_id) REFERENCES jobs(id)
);
CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_id);
CREATE INDEX IF NOT EXISTS idx_runs_serial ON runs(serial);
CREATE INDEX IF NOT EXISTS idx_runs_time ON runs(time);
"""


def _conn():
    ensure_dirs()
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _lock:
        c = _conn()
        try:
            c.executescript(SCHEMA)
            c.commit()
        finally:
            c.close()


def create_job(action: str, params: Dict[str, Any], job_type: str = "single") -> str:
    job_id = str(uuid.uuid4())
    now = datetime.now().isoformat(timespec="seconds")
    with _lock:
        c = _conn()
        try:
            c.execute(
                "INSERT INTO jobs(id,type,action,status,params,created_at) VALUES(?,?,?,?,?,?)",
                (job_id, job_type, action, "queued", json.dumps(params, ensure_ascii=False), now),
            )
            c.commit()
        finally:
            c.close()
    return job_id


def update_job(job_id: str, **fields):
    if not fields:
        return
    cols = []
    vals = []
    for k, v in fields.items():
        cols.append(f"{k}=?")
        vals.append(v)
    vals.append(job_id)
    with _lock:
        c = _conn()
        try:
            c.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id=?", vals)
            c.commit()
        finally:
            c.close()


def _insert_run_row(job_id: str, run: Dict[str, Any]):
    run_id = str(uuid.uuid4())
    cols = ["id","job_id","idx","time","host","serial","serial_short","model","software","software_after_flash","software_final","mac","upport_mode","status","note","flash_resp","firmware_used","backup_path","raw"]
    vals = [
        run_id,
        job_id,
        run.get("index") or run.get("idx"),
        run.get("time") or datetime.now().isoformat(timespec="seconds"),
        run.get("host"),
        run.get("serial"),
        run.get("serial_short"),
        run.get("model"),
        run.get("software"),
        run.get("software_after_flash"),
        run.get("software_final"),
        run.get("mac"),
        run.get("upport_mode"),
        run.get("status"),
        run.get("note"),
        run.get("flash_resp"),
        run.get("firmware_used"),
        run.get("backup_path"),
        json.dumps(run, ensure_ascii=False),
    ]
    with _lock:
        c = _conn()
        try:
            c.execute(f"INSERT INTO runs({','.join(cols)}) VALUES({','.join(['?']*len(cols))})", vals)
            c.commit()
        finally:
            c.close()
    return run_id


def add_run(job_id: str, run: Dict[str, Any], write_csv: bool = True):
    run_id = _insert_run_row(job_id, run)
    # keep CSV compatibility for batch-like runs
    if write_csv:
        try:
            append_batch_csv(run)
        except Exception:
            pass
    return run_id


def append_batch_csv(row: Dict[str, Any]):
    ensure_dirs()
    os.makedirs(BACKUP_ROOT, exist_ok=True)
    # mirror flasher/steps/batch.py behavior (best-effort)
    old_rows = []
    old_cols = []
    if os.path.isfile(CSV_PATH):
        with open(CSV_PATH, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            old_cols = list(reader.fieldnames or [])
            old_rows = list(reader)
    cols = old_cols + [k for k in row.keys() if k not in old_cols]
    if not cols:
        cols = list(row.keys())
    if old_cols and old_rows and cols == old_cols:
        with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=cols).writerow(row)
    else:
        with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in old_rows:
                w.writerow({k: (v if v is not None else "") for k, v in r.items()})
            w.writerow(row)


def list_jobs(limit: int = 100) -> List[Dict[str, Any]]:
    with _lock:
        c = _conn()
        try:
            cur = c.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
            return [dict(r) for r in cur.fetchall()]
        finally:
            c.close()


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        c = _conn()
        try:
            cur = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,))
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            c.close()


def list_runs(job_id: Optional[str] = None, q: Optional[str] = None, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM runs WHERE 1=1"
    args: List[Any] = []
    if job_id:
        sql += " AND job_id=?"
        args.append(job_id)
    if status:
        sql += " AND status=?"
        args.append(status)
    if q:
        like = f"%{q}%"
        sql += " AND (serial LIKE ? OR serial_short LIKE ? OR model LIKE ? OR note LIKE ? OR host LIKE ?)"
        args.extend([like, like, like, like, like])
    sql += " ORDER BY time DESC LIMIT ?"
    args.append(limit)
    with _lock:
        c = _conn()
        try:
            cur = c.execute(sql, args)
            return [dict(r) for r in cur.fetchall()]
        finally:
            c.close()


def import_csv_if_needed():
    """Import existing batch_log.csv into SQLite if DB has no runs yet."""
    init_db()
    if not os.path.isfile(CSV_PATH):
        return {"imported": 0}
    with _lock:
        c = _conn()
        try:
            cur = c.execute("SELECT COUNT(*) as n FROM runs")
            n = cur.fetchone()["n"]
            if n > 0:
                return {"imported": 0, "skipped": True}
        finally:
            c.close()
    imported = 0
    # create a synthetic legacy job
    job_id = create_job("import_csv", {"source": CSV_PATH}, job_type="import")
    update_job(job_id, status="running", started_at=datetime.now().isoformat(timespec="seconds"))
    try:
        with open(CSV_PATH, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if not any(v for v in row.values() if v not in (None, "")):
                    continue
                # do not rewrite CSV back while importing from it
                add_run(job_id, dict(row), write_csv=False)
                imported += 1
        update_job(job_id, status="success", finished_at=datetime.now().isoformat(timespec="seconds"), summary=f"Imported {imported} rows from batch_log.csv")
    except Exception as e:
        update_job(job_id, status="failed", finished_at=datetime.now().isoformat(timespec="seconds"), error=str(e))
    return {"imported": imported}
