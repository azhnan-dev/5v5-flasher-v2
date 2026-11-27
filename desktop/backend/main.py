import asyncio
import json
import os
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .paths import ensure_dirs, REPO_ROOT, FLASHER_DIR, BACKUP_ROOT
from .network import get_interfaces
from .history import init_db, import_csv_if_needed, list_jobs, get_job, list_runs
from .jobs.manager import manager
from .flasher_ops import run_action, ACTIONS

app = FastAPI(title="5v5 Flasher Desktop Backend", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class JobCreate(BaseModel):
    action: str
    params: Dict[str, Any] = {}
    type: Optional[str] = None


@app.on_event("startup")
def on_startup():
    import threading
    ensure_dirs()
    init_db()
    # run CSV import in background so server startup is not blocked
    def _bg():
        try:
            import_csv_if_needed()
        except Exception:
            pass
    threading.Thread(target=_bg, daemon=True).start()


@app.get("/health")
def health():
    return {"ok": True, "repo": REPO_ROOT, "flasher": FLASHER_DIR, "backup": BACKUP_ROOT}


@app.get("/network/interfaces")
def network_interfaces():
    try:
        return get_interfaces()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/actions")
def actions():
    return {"actions": sorted(ACTIONS.keys())}


@app.post("/jobs")
def create_job_endpoint(body: JobCreate):
    action = body.action
    if action not in ACTIONS:
        raise HTTPException(status_code=400, detail=f"Unknown action: {action}")
    job_type = body.type or ("batch" if action == "batch" else "single")
    job = manager.create(action, body.params or {}, job_type=job_type)
    manager.start(job, run_action)
    return {"job_id": job.id, "status": job.status, "action": job.action}


@app.get("/jobs")
def list_jobs_endpoint(limit: int = 100):
    # merge in-memory status
    db_jobs = list_jobs(limit=limit)
    for j in db_jobs:
        mem = manager.get(j["id"])
        if mem:
            j["live_status"] = mem.status
    return {"jobs": db_jobs}


@app.get("/jobs/{job_id}")
def get_job_endpoint(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    mem = manager.get(job_id)
    if mem:
        job["live_status"] = mem.status
        job["error"] = mem.error
        job["run_count"] = len(mem.runs)
    return job


@app.post("/jobs/{job_id}/stop")
def stop_job(job_id: str):
    ok = manager.stop(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="job not found")
    return {"ok": True}


@app.get("/jobs/{job_id}/stream")
async def stream_job(job_id: str):
    job = manager.get(job_id)
    if not job:
        # allow streaming finished? no in-memory queue; return 404
        raise HTTPException(status_code=404, detail="job not found (or finished and no longer in memory)")

    async def event_gen():
        # initial status
        yield f"data: {json.dumps({'type':'status','status': job.status, 'action': job.action}, ensure_ascii=False)}\n\n"
        loop = asyncio.get_running_loop()
        while True:
            try:
                item = await loop.run_in_executor(None, lambda: job.events.get(timeout=1.0))
            except Exception:
                item = None
            if item is not None:
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                if item.get("type") == "end":
                    break
            else:
                # keepalive
                yield ": keepalive\n\n"
                if job.status in ("success","failed","warning","stopped") and job.events.empty():
                    yield f"data: {json.dumps({'type':'end','status': job.status}, ensure_ascii=False)}\n\n"
                    break
    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.get("/history")
def history(q: Optional[str] = None, status: Optional[str] = None, job_id: Optional[str] = None, limit: int = 500):
    return {"runs": list_runs(job_id=job_id, q=q, status=status, limit=limit)}


@app.get("/history/jobs")
def history_jobs(limit: int = 100):
    return {"jobs": list_jobs(limit=limit)}


@app.get("/config/defaults")
def defaults():
    from .flasher_ops import find_file, XML_NAMES, BIN_NAMES
    return {
        "hosts": ["192.168.18.1", "192.168.100.1"],
        "default_xml": find_file(XML_NAMES),
        "default_bin": find_file(BIN_NAMES),
        "backup_root": BACKUP_ROOT,
    }
