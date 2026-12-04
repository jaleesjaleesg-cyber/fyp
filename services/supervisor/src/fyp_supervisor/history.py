"""Canonical detailed history; recording a report never executes a tool.

Logical project/folder names confer no filesystem access. B302 registers actual
workspace boundaries; M4's execution gateway will supply verified tool results.
The authenticated reporting API labels every action as an owner report.
"""
import hashlib
import json
import re
from pathlib import PurePosixPath
from fyp_contracts.models import (identifier, now, prefixed_id, HistorySessionSummary,
                                 HistoryDetail, SessionFolderLinkRecord)
from fyp_supervisor.policy import require_owner


def relative_name(value):
    if not value or value.startswith(("/", "\\")) or "\\" in value or re.match(r"^[A-Za-z]:", value) or "\x00" in value:
        raise ValueError("Expected a project-relative name")
    path = PurePosixPath(value)
    if ".." in path.parts or str(path) != value:
        raise ValueError("Use a normalized relative name without traversal")
    if len(value) > 4096:
        raise ValueError("Relative name is too long")
    return value


def capture_event(db, *, session_id, kind, data):
    """Called inside Store.event's transaction for real chat/job transitions too."""
    row = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise KeyError("Session not found")
    latest = db.execute("SELECT created_at FROM events WHERE session_id=? ORDER BY session_sequence DESC LIMIT 1", (session_id,)).fetchone()
    stamp = latest[0] if latest else row["created_at"]
    conversation = db.execute("SELECT title FROM conversations WHERE session_id=?", (session_id,)).fetchone()
    title = conversation[0] if conversation else ("Local check" if kind.startswith("job.") else "Session")
    db.execute("""INSERT INTO session_details(session_id,title,started_at,updated_at,execution_locations_json,participants_json)
                  VALUES (?,?,?,?,'[]','["user"]') ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at""",
               (session_id, title, row["created_at"], stamp))
    if kind in {"message.started", "job.started"}:
        details = db.execute("SELECT execution_locations_json FROM session_details WHERE session_id=?", (session_id,)).fetchone()
        locations = set(json.loads(details[0]))
        explicit_loc = data.get("location") if isinstance(data, dict) else None
        if explicit_loc in {"local_runtime", "external_provider", "local_process"}:
            locations.add(explicit_loc)
        else:
            locations.add("local_runtime" if kind.startswith("message.") else "local_process")
        db.execute("UPDATE session_details SET execution_locations_json=?,participants_json=? WHERE session_id=?",
                   (json.dumps(sorted(locations)), json.dumps(["user", "assistant"] if kind.startswith("message.") else ["user", "synthetic_worker"]), session_id))
    # Policy observations and generic events never imply completed work.
    if kind in {"message.queued", "message.started", "job.queued", "job.recovered", "job.started"}:
        db.execute("UPDATE session_details SET outcome='in_progress',ended_at=NULL WHERE session_id=?", (session_id,))
    if kind in {"message.completed", "message.failed", "message.cancelled", "job.completed", "job.failed", "job.cancelled"}:
        statuses = [r[0] for r in db.execute("SELECT status FROM jobs WHERE session_id=?", (session_id,))]
        statuses += [r[0] for r in db.execute("SELECT status FROM messages WHERE role='assistant' AND conversation_id IN (SELECT id FROM conversations WHERE session_id=?)", (session_id,))]
        if any(s in {"queued", "running", "pending", "streaming", "cancel_requested"} for s in statuses):
            outcome = "in_progress"
        else:
            outcomes = {"succeeded" if s in {"complete", "completed"} else s for s in statuses}
            outcome = outcomes.pop() if len(outcomes) == 1 else "mixed"
            if data.get("reason") == "restart" and outcome == "failed":
                outcome = "interrupted"
        db.execute("UPDATE session_details SET outcome=?,ended_at=? WHERE session_id=?", (outcome, None if outcome == "in_progress" else stamp, session_id))


class History:
    def __init__(self, store):
        self.store = store
        # Backfill actual legacy sessions, not fabricated folder work. No event
        # is emitted for a migration/backfill, preserving historical sequences.
        with store.transaction() as db:
            for row in db.execute("SELECT s.* FROM sessions s LEFT JOIN session_details d ON d.session_id=s.id WHERE d.session_id IS NULL").fetchall():
                last = db.execute("SELECT kind,data FROM events WHERE session_id=? ORDER BY session_sequence DESC LIMIT 1", (row["id"],)).fetchone()
                capture_event(db, session_id=row["id"], kind=last["kind"] if last else "history.backfill", data=json.loads(last["data"]) if last else {})

    def _owner(self, caller):
        require_owner(caller, self.store.identity["user_id"])

    def _project(self, db, project_id):
        row = db.execute("SELECT * FROM projects WHERE id=? AND user_id=?", (str(project_id), self.store.identity["user_id"])).fetchone()
        if row is None:
            raise KeyError("Project not found")
        return row

    def _session(self, db, session_id):
        row = db.execute("SELECT * FROM sessions WHERE id=? AND user_id=?", (str(session_id), self.store.identity["user_id"])).fetchone()
        if row is None:
            raise KeyError("Session not found")
        return row

    def project(self, caller, name):
        self._owner(caller)
        name = name.strip()
        if not name or len(name) > 200:
            raise ValueError("Project name must contain 1..200 characters")
        with self.store.transaction() as db:
            project = identifier()
            db.execute("INSERT INTO projects VALUES (?,?,?)", (project, caller.user_id, name))
            return {"version": 1, "project_id": project, "user_id": caller.user_id, "name": name}

    def folder(self, caller, project_id, path):
        """Register logical history labels only; never read or write the path."""
        self._owner(caller)
        path = relative_name(path)
        with self.store.transaction() as db:
            project = self._project(db, project_id)["id"]
            parent = None
            parts = ["."] + ([str(p) for p in reversed(PurePosixPath(path).parents) if str(p) != "."] + [path] if path != "." else [])
            for part in parts:
                row = db.execute("SELECT id FROM folders WHERE project_id=? AND relative_path=? AND retired_at IS NULL", (project, part)).fetchone()
                if row:
                    parent = row[0]
                else:
                    folder = identifier(); stamp = now()
                    db.execute("""INSERT INTO folders(id,project_id,parent_id,relative_path,created_at,updated_at)
                                  VALUES (?,?,?,?,?,?)""", (folder, project, parent, part, stamp, stamp))
                    parent = folder
            return {"version": 1, "folder_id": parent, "project_id": project, "relative_path": path,
                    "filesystem_registered": False}

    def validate_scope(self, db, project_id, folder_ids):
        project = str(project_id) if project_id is not None else None
        if project is not None:
            self._project(db, project)
        for folder_id in folder_ids:
            row = db.execute("SELECT * FROM folders WHERE id=? AND project_id=?", (str(folder_id), project)).fetchone()
            if row is None:
                raise ValueError("Folder is outside the selected project")
        return project

    def create(self, caller, request):
        self._owner(caller)
        if not request.title.strip():
            raise ValueError("Session title is empty")
        with self.store.transaction() as db:
            project = self.validate_scope(db, request.project_id, request.folder_ids)
            session = identifier(); stamp = now()
            db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (session, caller.user_id, project, stamp))
            event = self.store.event(db, session_id=session, job_id=None, kind="session.created", data={"record_source": "direct_owner_command"})
            db.execute("UPDATE session_details SET title=? WHERE session_id=?", (request.title.strip(), session))
            for folder in dict.fromkeys(str(f) for f in request.folder_ids):
                self._link(db, session, folder, event, "attempted", "in_progress", "Session linked; no work recorded", 0, 0, 0)
            from fyp_supervisor.projections import queue_session
            queue_session(db, session)
            return self._summary(db, self._session(db, session))

    def _summary(self, db, session):
        detail = db.execute("SELECT * FROM session_details WHERE session_id=?", (session["id"],)).fetchone()
        data = {key: detail[key] for key in ("title", "outcome", "summary", "started_at", "updated_at", "ended_at")}
        data.update(participants=json.loads(detail["participants_json"]), execution_locations=json.loads(detail["execution_locations_json"]),
                    session_id=session["id"], user_id=session["user_id"], project_id=session["project_id"],
                    event_count=db.execute("SELECT count(*) FROM events WHERE session_id=?", (session["id"],)).fetchone()[0])
        return HistorySessionSummary.model_validate(data, strict=False).model_dump(mode="json")

    def list(self, caller, *, project_id=None, limit=100):
        self._owner(caller)
        with self.store.lock:
            db = self.store.db
            if project_id is not None:
                self._project(db, project_id)
            rows = db.execute("""SELECT s.* FROM sessions s JOIN session_details d ON d.session_id=s.id
                WHERE s.user_id=? AND (? IS NULL OR s.project_id=?) ORDER BY d.updated_at DESC,s.id DESC LIMIT ?""",
                (caller.user_id, project_id, project_id, max(1, min(limit, 100)))).fetchall()
            return {"version": 1, "sessions": [self._summary(db, row) for row in rows]}

    def _link(self, db, session, folder_id, event, kind, outcome, summary, attempts, failures, completed, *, relationship="direct"):
        folder = db.execute("SELECT * FROM folders WHERE id=?", (folder_id,)).fetchone()
        stamp = now()
        db.execute("""INSERT INTO session_folder_links(session_id,project_id,folder_id,relationship,activity_kind,
            first_event_id,last_event_id,first_activity_at,last_activity_at,summary,outcome,attempt_count,failure_count,completed_count)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id,folder_id) DO UPDATE SET
            relationship=CASE WHEN relationship='direct' OR excluded.relationship='direct' THEN 'direct' ELSE 'descendant_rollup' END,
            activity_kind=CASE WHEN attempt_count=0 THEN excluded.activity_kind WHEN activity_kind=excluded.activity_kind THEN activity_kind ELSE 'mixed' END,
            last_event_id=excluded.last_event_id,last_activity_at=excluded.last_activity_at,
            summary=CASE WHEN relationship='direct' AND excluded.relationship='descendant_rollup' THEN summary ELSE excluded.summary END,
            outcome=CASE WHEN attempt_count=0 THEN excluded.outcome WHEN outcome=excluded.outcome THEN outcome ELSE 'mixed' END,
            attempt_count=attempt_count+excluded.attempt_count,failure_count=failure_count+excluded.failure_count,
            completed_count=completed_count+excluded.completed_count""",
            (session, folder["project_id"], folder_id, relationship, kind, event, event, stamp, stamp, summary[:400], outcome, attempts, failures, completed))

    def record(self, caller, request):
        self._owner(caller)
        if (request.artifact_name is None) != (request.artifact_content is None):
            raise ValueError("Artifact name and content must be supplied together")
        if request.artifact_name is not None:
            relative_name(request.artifact_name)
        # Arguments are data, never shell code or grants. Credential-bearing
        # fields are refused before any event or artifact can be committed.
        def private_keys(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key.lower().replace('-', '_') in {"password", "secret", "token", "api_key", "authorization", "credential", "access_token", "private_key"}:
                        raise ValueError("Credentials must not be recorded in action arguments")
                    private_keys(item)
            elif isinstance(value, list):
                for item in value:
                    private_keys(item)
        private_keys(request.arguments)
        arguments = json.dumps(request.arguments, allow_nan=False)
        if len(arguments.encode()) > 8000:
            raise ValueError("Action arguments exceed history limit")
        with self.store.transaction() as db:
            session = self._session(db, str(request.session_id)); project = session["project_id"]
            if request.project_id is not None and str(request.project_id) != project:
                raise ValueError("Action project does not match the session")
            request_hash = hashlib.sha256(request.model_dump_json(exclude={"idempotency_key"}).encode()).hexdigest()
            existing = db.execute("SELECT * FROM commands WHERE user_id=? AND idempotency_key=?", (caller.user_id, request.idempotency_key)).fetchone()
            if existing:
                if existing["request_sha256"] != request_hash:
                    raise ValueError("Idempotency key reused with different input")
                previous = db.execute("SELECT id,data FROM events WHERE session_id=? AND kind LIKE 'action.%' AND json_extract(data,'$.command_id')=?", (session["id"], existing["id"])).fetchone()
                if previous is None:
                    raise ValueError("Idempotency key belongs to another command")
                payload = json.loads(previous["data"])
                return {"version": 1, "action_id": payload["action_id"], "event_id": previous["id"],
                        "artifact_id": payload["artifact_id"], "record_source": "owner_report"}
            last = db.execute("SELECT kind FROM events WHERE session_id=? ORDER BY session_sequence DESC LIMIT 1", (session["id"],)).fetchone()
            if last and last[0] == "session.finished":
                raise ValueError("Session is closed; create a new session for another attempt")
            folders = []
            for path in dict.fromkeys(request.target_paths):
                relative_name(path)
                row = db.execute("SELECT * FROM folders WHERE project_id=? AND relative_path=? AND retired_at IS NULL", (project, path)).fetchone()
                if row is None:
                    raise ValueError("Target folder must be explicitly registered in this project")
                folders.append(row)
            action = identifier(); stamp = now()
            artifact = identifier() if request.artifact_name is not None else None
            command = identifier()
            db.execute("INSERT INTO commands VALUES (?,?,?,?,?,?)", (command, caller.user_id, request.idempotency_key, request_hash, "direct_ui", stamp))
            event = self.store.event(db, session_id=session["id"], job_id=None, kind="action." + request.status,
                data={"action_id": action, "artifact_id": artifact, "command_id": command, "record_source": "owner_report", "tool_identity": request.tool_identity,
                      "status": request.status, "operation_kind": request.operation_kind})
            db.execute("""INSERT INTO session_actions(id,session_id,event_id,tool_identity,operation_kind,arguments_json,
                started_at,ended_at,status,target_paths_json,result_summary,error,side_effect_status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (action, session["id"], event, request.tool_identity, request.operation_kind,
                arguments, stamp, stamp, request.status, json.dumps(request.target_paths), request.result_summary, request.error,
                "uncertain" if request.operation_kind in {"modify", "execute"} else "none"))
            outcome = {"attempted": "in_progress", "succeeded": "succeeded", "failed": "failed", "cancelled": "cancelled", "interrupted": "interrupted"}[request.status]
            kind = "observed" if request.operation_kind in {"observe", "analyze"} and request.status == "succeeded" else ("modified" if request.status == "succeeded" else ("failed" if request.status == "failed" else "attempted"))
            summary = request.result_summary.strip() or f"{request.operation_kind}: {request.status}"
            # One event reaching a shared ancestor is counted once, even if it
            # touches two sibling folders. Ancestor summaries reveal no child text.
            direct_ids = {r["id"] for r in folders}; ancestors = set()
            for folder in folders:
                self._link(db, session["id"], folder["id"], event, kind, outcome, summary, 1, int(request.status == "failed"), int(request.status == "succeeded" and request.operation_kind in {"modify", "execute"}))
                parent = folder["parent_id"]
                while parent:
                    if parent not in direct_ids:
                        ancestors.add(parent)
                    parent = db.execute("SELECT parent_id FROM folders WHERE id=?", (parent,)).fetchone()[0]
            for parent in ancestors:
                self._link(db, session["id"], parent, event, kind, outcome, "Activity in descendant folders; open session for detail", 1, int(request.status == "failed"), int(request.status == "succeeded" and request.operation_kind in {"modify", "execute"}), relationship="descendant_rollup")
            if request.artifact_name is not None:
                raw = request.artifact_content.encode(); digest = hashlib.sha256(raw).hexdigest()
                source = self.store.event(db, session_id=session["id"], job_id=None, kind="artifact.recorded",
                    data={"artifact_id": artifact, "content": request.artifact_content, "record_source": "owner_report"})
                db.execute("""INSERT INTO session_artifacts(id,session_id,event_id,relative_name,sha256,byte_size,media_type,storage_location,created_at)
                              VALUES (?,?,?,?,?,?,?,?,?)""", (artifact, session["id"], source, request.artifact_name, digest, len(raw), request.artifact_media_type, "event:" + source, stamp))
            if request.decision:
                db.execute("INSERT INTO session_decisions(id,session_id,source_event_id,project_id,statement,created_at,updated_at) VALUES (?,?,?,?,?,?,?)", (identifier(), session["id"], event, project, request.decision, stamp, stamp))
            if request.open_item:
                db.execute("INSERT INTO session_open_items(id,session_id,project_id,text,created_at,updated_at) VALUES (?,?,?,?,?,?)", (identifier(), session["id"], project, request.open_item, stamp, stamp))
            if request.resolve_open_items:
                if request.status != "succeeded":
                    raise ValueError("Only a successful report can resolve this session's open items")
                db.execute("UPDATE session_open_items SET status='resolved',resolved_by_session_id=?,updated_at=? WHERE session_id=? AND status='open'", (session["id"], stamp, session["id"]))
            from fyp_supervisor.projections import queue_session
            queue_session(db, session["id"])
            return {"version": 1, "action_id": action, "event_id": event, "artifact_id": artifact, "record_source": "owner_report"}

    def finish(self, caller, session_id, request):
        self._owner(caller)
        if not request.summary.strip():
            raise ValueError("Session summary is empty")
        with self.store.transaction() as db:
            session = self._session(db, session_id)
            if db.execute("SELECT 1 FROM jobs WHERE session_id=? AND status IN ('queued','running','cancel_requested')", (session_id,)).fetchone() or db.execute("SELECT 1 FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE session_id=?) AND status IN ('pending','streaming','cancel_requested')", (session_id,)).fetchone():
                raise ValueError("Session still has active work")
            prior_failure = db.execute("SELECT 1 FROM session_actions WHERE session_id=? AND status IN ('failed','interrupted','cancelled')", (session_id,)).fetchone()
            prior_failure = prior_failure or db.execute("SELECT 1 FROM jobs WHERE session_id=? AND status IN ('failed','cancelled')", (session_id,)).fetchone()
            prior_failure = prior_failure or db.execute("SELECT 1 FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE session_id=?) AND status IN ('failed','cancelled')", (session_id,)).fetchone()
            if request.outcome == "succeeded" and prior_failure:
                raise ValueError("Earlier failed attempts must remain visible; choose mixed")
            self.store.event(db, session_id=session["id"], job_id=None, kind="session.finished", data={"outcome": request.outcome, "record_source": "owner_report"})
            stamp = now()
            db.execute("UPDATE session_details SET outcome=?,summary=?,ended_at=?,updated_at=? WHERE session_id=?", (request.outcome, request.summary, stamp, stamp, session_id))
            db.execute("UPDATE session_folder_links SET outcome=?,last_activity_at=? WHERE session_id=? AND attempt_count=0", (request.outcome, stamp, session_id))
            from fyp_supervisor.projections import queue_session
            queue_session(db, session_id)
            return self._summary(db, session)

    def detail(self, caller, session_id, *, after=0, limit=256):
        self._owner(caller)
        with self.store.lock:
            db = self.store.db; session = self._session(db, session_id)
            rows = db.execute("SELECT * FROM events WHERE session_id=? AND session_sequence>? ORDER BY session_sequence LIMIT ?", (session_id, after, limit + 1)).fetchall()
            events = [{"version": 1, "event_id": r["id"], "seq": r["seq"], "session_sequence": r["session_sequence"], "session_id": r["session_id"], "job_id": r["job_id"], "user_id": r["user_id"], "machine_id": r["machine_id"], "created_at": r["created_at"], "kind": r["kind"], "data": json.loads(r["data"])} for r in rows[:limit]]
            links = []
            for row in db.execute("SELECT l.*,f.relative_path FROM session_folder_links l JOIN folders f ON f.id=l.folder_id WHERE l.session_id=? ORDER BY f.relative_path", (session_id,)):
                keys = ("session_id", "project_id", "folder_id", "relative_path", "relationship", "activity_kind", "summary", "outcome", "attempt_count", "failure_count", "completed_count", "first_activity_at", "last_activity_at")
                link = {k: row[k] for k in keys}; link.update(prefixed_session_id=prefixed_id("session", row["session_id"]), prefixed_folder_id=prefixed_id("folder", row["folder_id"]))
                links.append(SessionFolderLinkRecord.model_validate(link, strict=False).model_dump(mode="json"))
            def records(table):
                return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE session_id=? ORDER BY rowid", (session_id,))]
            from fyp_supervisor.conversations import _message
            messages = [_message(r) for r in db.execute("SELECT * FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE session_id=?) ORDER BY created_at,rowid", (session_id,))]
            result = {"version": 1, "session": self._summary(db, session), "folder_links": links,
                      "actions": [{**r, "record_source": "owner_report", "execution_timing_verified": False} for r in records("session_actions")], "artifacts": records("session_artifacts"),
                      "decisions": records("session_decisions"), "open_items": records("session_open_items"),
                      "events": events, "messages": messages,
                      "events_after": events[-1]["session_sequence"] if events else after, "has_more_events": len(rows) > limit}
            return HistoryDetail.model_validate(result, strict=False).model_dump(mode="json")

    def artifact(self, caller, artifact_id):
        self._owner(caller)
        with self.store.lock:
            row = self.store.db.execute("SELECT a.* FROM session_artifacts a JOIN sessions s ON s.id=a.session_id WHERE a.id=? AND s.user_id=?", (artifact_id, caller.user_id)).fetchone()
            if row is None:
                raise KeyError("Artifact not found")
            event = self.store.db.execute("SELECT data FROM events WHERE id=? AND session_id=?", (row["event_id"], row["session_id"])).fetchone()
            if event is None:
                raise ValueError("Artifact source is unavailable")
            content = json.loads(event[0])["content"]
            if hashlib.sha256(content.encode()).hexdigest() != row["sha256"] or len(content.encode()) != row["byte_size"]:
                raise ValueError("Artifact content does not match recorded hash")
            return {"version": 1, "artifact_id": artifact_id, "sha256": row["sha256"], "byte_size": row["byte_size"], "content": content}
