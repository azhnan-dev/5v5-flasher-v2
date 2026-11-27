import json
import queue
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Optional

from ..history import create_job, update_job, add_run


@dataclass
class Job:
    id: str
    action: str
    params: Dict[str, Any]
    job_type: str = "single"
    status: str = "queued"
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    result: Any = None
    error: Optional[str] = None
    events: "queue.Queue[Dict[str, Any]]" = field(default_factory=lambda: queue.Queue(maxsize=1000))
    cancel_event: threading.Event = field(default_factory=threading.Event)
    runs: list = field(default_factory=list)

    def emit(self, event: Dict[str, Any]):
        if "ts" not in event:
            event["ts"] = datetime.now().isoformat(timespec="seconds")
        try:
            self.events.put_nowait(event)
        except queue.Full:
            try:
                self.events.get_nowait()
            except Exception:
                pass
            try:
                self.events.put_nowait(event)
            except Exception:
                pass


class JobManager:
    def __init__(self):
        self.jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()
        self._hw_lock = threading.Lock()  # serialize hardware-affecting jobs

    def create(self, action: str, params: Dict[str, Any], job_type: str = "single") -> Job:
        job_id = create_job(action, params, job_type=job_type)
        job = Job(id=job_id, action=action, params=params, job_type=job_type)
        with self._lock:
            self.jobs[job_id] = job
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self.jobs.get(job_id)

    def start(self, job: Job, fn: Callable[[Job], Any]):
        def runner():
            acquired = False
            try:
                # serialize hardware jobs (all current actions touch modem/network in practice)
                self._hw_lock.acquire()
                acquired = True
                job.status = "running"
                job.started_at = datetime.now().isoformat(timespec="seconds")
                update_job(job.id, status="running", started_at=job.started_at)
                job.emit({"type": "status", "status": "running", "action": job.action})
                result = fn(job)
                job.result = result
                if job.cancel_event.is_set() and job.status == "running":
                    job.status = "stopped"
                elif job.status == "running":
                    # infer from result
                    st = None
                    if isinstance(result, dict):
                        st = result.get("status")
                    if st in ("failed", "error"):
                        job.status = "failed"
                    elif st in ("warning",):
                        job.status = "warning"
                    else:
                        job.status = "success"
            except Exception as e:
                job.error = f"{e}\n{traceback.format_exc()}"
                job.status = "failed"
                job.emit({"type": "error", "message": str(e), "traceback": traceback.format_exc()})
            finally:
                job.finished_at = datetime.now().isoformat(timespec="seconds")
                summary = None
                try:
                    if isinstance(job.result, dict):
                        summary = json.dumps({k: job.result.get(k) for k in ("status","note","serial_short","model","count","processed") if k in job.result}, ensure_ascii=False)
                except Exception:
                    summary = None
                update_job(job.id, status=job.status, finished_at=job.finished_at, summary=summary, error=job.error)
                job.emit({"type": "status", "status": job.status, "finished_at": job.finished_at})
                job.emit({"type": "end", "status": job.status})
                if acquired:
                    try:
                        self._hw_lock.release()
                    except Exception:
                        pass
        t = threading.Thread(target=runner, daemon=True)
        t.start()
        return job

    def stop(self, job_id: str) -> bool:
        job = self.get(job_id)
        if not job:
            return False
        job.cancel_event.set()
        job.emit({"type": "log", "level": "WARN", "message": "Permintaan stop diterima..."})
        return True


manager = JobManager()
