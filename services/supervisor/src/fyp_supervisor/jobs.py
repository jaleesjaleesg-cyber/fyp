"""Durable bounded synthetic work. No model/runtime/OS tools are enabled."""
import hashlib
import json
import threading
from fyp_contracts.models import identifier, now, Job
from fyp_supervisor.policy import Gateway, PolicyDenied, require_owner, issue_local_grant

TERMINAL = {"completed", "cancelled", "failed"}


def public_job(row):
    data = dict(row)
    data["job_id"] = data.pop("id")
    data.pop("command_id")
    data["version"] = 1
    return Job.model_validate_json(json.dumps(data)).model_dump(mode="json")


class Jobs:
    def __init__(self, store, *, customizations=None, arbitrator=None):
        self.store = store
        from fyp_supervisor.customization import Customizations
        self.customizations = customizations or Customizations(store)
        self.arbitrator = arbitrator
        self.gateway = Gateway(store)
        self.stopping = threading.Event()
        self.wakeup = threading.Event()
        self._cancelled_jobs: set[str] = set()
        self.thread = None

    def pinned_customization(self, job_id):
        with self.store.lock:
            return self.customizations.snapshot_for(self.store.db, "job", str(job_id))

    def start(self):
        with self.store.transaction() as db:
            for row in db.execute("SELECT * FROM jobs WHERE status='running'").fetchall():
                db.execute("UPDATE jobs SET status='queued',updated_at=? WHERE id=?", (now(), row["id"]))
                self.store.event(db, session_id=row["session_id"], job_id=row["id"], kind="job.recovered", data={"checkpoint": row["progress"]})
        self.thread = threading.Thread(target=self._run, name="fyp-synthetic-worker", daemon=False)
        self.thread.start()

    def close(self):
        self.stopping.set(); self.wakeup.set()
        if self.arbitrator is not None:
            self.arbitrator.notify()
        if self.thread is not None:
            self.thread.join(timeout=5)
            if self.thread.is_alive():
                raise RuntimeError("Synthetic worker did not stop")

    def create(self, caller, request):
        require_owner(caller, self.store.identity["user_id"])
        request_hash = hashlib.sha256(request.model_dump_json(exclude={"idempotency_key"}).encode()).hexdigest()
        with self.store.transaction() as db:
            existing = db.execute("SELECT * FROM commands WHERE user_id=? AND idempotency_key=?", (caller.user_id, request.idempotency_key)).fetchone()
            if existing:
                if existing["request_sha256"] != request_hash:
                    raise ValueError("Idempotency key reused with different input")
                return public_job(db.execute("SELECT * FROM jobs WHERE command_id=?", (existing["id"],)).fetchone())
            if db.execute("SELECT count(*) FROM jobs WHERE status NOT IN ('completed','cancelled','failed')").fetchone()[0] >= 10:
                raise ValueError("Local check queue is full")
            command, session, job = identifier(), identifier(), identifier()
            db.execute("INSERT INTO commands VALUES (?,?,?,?,?,?)", (command, caller.user_id, request.idempotency_key, request_hash, "direct_ui", now()))
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (session, caller.user_id, None, now()))
            grant = issue_local_grant(db, store=self.store, caller=caller, command_id=command, job_id=job)
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (job, session, caller.user_id, grant, command, "queued", 0, request.steps, request.delay_ms, now(), now(), None))
            pinned = self.customizations.pin_current(db, "job", job)
            self.store.event(db, session_id=session, job_id=job, kind="job.queued",
                             data={"steps": request.steps, "capability": "synthetic.run", "location": "local_process",
                                   "customization_revision": pinned["revision_number"], "customization_sha256": pinned["effective_sha256"]})
            result = public_job(db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())
        self.wakeup.set()
        return result

    def list(self):
        with self.store.lock:
            return [public_job(row) for row in self.store.db.execute("SELECT * FROM jobs ORDER BY created_at DESC,id DESC LIMIT 50")]

    def control(self, caller, job_id, *, revoke=False):
        require_owner(caller, self.store.identity["user_id"])
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=? AND user_id=?", (job_id, caller.user_id)).fetchone()
            if row is None:raise KeyError("Job not found")
            if revoke:
                db.execute("UPDATE grants SET revoked_at=? WHERE id=?", (now(), row["grant_id"]))
                self.store.event(db, session_id=row["session_id"], job_id=job_id, kind="grant.revoked", data={})
                self._cancelled_jobs.add(job_id)
            elif row["status"] not in TERMINAL:
                status = "cancelled" if row["status"] == "queued" else "cancel_requested"
                db.execute("UPDATE jobs SET status=?,updated_at=? WHERE id=?", (status, now(), job_id))
                self.store.event(db, session_id=row["session_id"], job_id=job_id, kind="job."+status, data={"checkpoint": row["progress"]})
                self._cancelled_jobs.add(job_id)
            result = public_job(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        self.wakeup.set()
        if self.arbitrator is not None:
            self.arbitrator.notify()
        return result

    def _step(self, db, row):
        if row["status"] in TERMINAL:return
        if row["status"] == "cancel_requested":
            db.execute("UPDATE jobs SET status='cancelled',updated_at=? WHERE id=?", (now(), row["id"]))
            self.store.event(db, session_id=row["session_id"], job_id=row["id"], kind="job.cancelled", data={"checkpoint": row["progress"]})
            return
        snapshot = self.customizations.snapshot_for(db, "job", row["id"])
        pin_meta = {"customization_revision": snapshot["revision_number"], "customization_sha256": snapshot["effective_sha256"]}
        progress = row["progress"]+1
        status = "completed" if progress == row["steps"] else "running"
        db.execute("UPDATE jobs SET status=?,progress=?,updated_at=? WHERE id=?", (status, progress, now(), row["id"]))
        if row["status"] == "queued":
            self.store.event(db, session_id=row["session_id"], job_id=row["id"], kind="job.started", data={"checkpoint": row["progress"], **pin_meta})
        self.store.event(db, session_id=row["session_id"], job_id=row["id"], kind="job.progress", data={"completed": progress, "total": row["steps"], **pin_meta})
        if status == "completed":
            self.store.event(db, session_id=row["session_id"], job_id=row["id"], kind="job.completed", data={"steps": progress, **pin_meta})

    def _run(self):
        from contextlib import nullcontext
        while not self.stopping.is_set():
            with self.store.lock:
                row = self.store.db.execute("SELECT * FROM jobs WHERE status IN ('queued','running','cancel_requested') ORDER BY created_at,id LIMIT 1").fetchone()
            if row is None:
                self.wakeup.wait(.2); self.wakeup.clear();continue
            if self.arbitrator is not None and row["status"] != "cancel_requested" and row["id"] not in self._cancelled_jobs:
                jid = row["id"]
                self.arbitrator.wait_background_turn(
                    self.stopping,
                    label=f"job:{jid[:8]}",
                    max_wait=120.0,
                    abort_check=lambda j=jid: j in self._cancelled_jobs,
                )
                if self.stopping.is_set():
                    break
                with self.store.lock:
                    fresh = self.store.db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
                if fresh is None or fresh["status"] in TERMINAL:
                    continue
                row = fresh
            slot = self.arbitrator.background_slot(f"job:{row['id'][:8]}") if (self.arbitrator is not None and row["status"] != "cancel_requested") else nullcontext()
            try:
                with slot:
                    self.gateway.execute(job_id=row["id"], capability="synthetic.run", location="local_process", operation=self._step)
            except Exception as exc:
                with self.store.transaction() as db:
                    current = db.execute("SELECT status FROM jobs WHERE id=?", (row["id"],)).fetchone()[0]
                    if current not in TERMINAL:
                        # Preserve a pending cancel as cancelled even if its
                        # grant expired/revoked before the next checkpoint.
                        status = "cancelled" if current == "cancel_requested" else "failed"
                        message = str(exc) if isinstance(exc, PolicyDenied) else "Internal synthetic check error"
                        db.execute("UPDATE jobs SET status=?,error=?,updated_at=? WHERE id=?", (status, message, now(), row["id"]))
                        self.store.event(db, session_id=row["session_id"], job_id=row["id"], kind="job."+status, data={"reason": message})
            self.stopping.wait(row["delay_ms"]/1000)
