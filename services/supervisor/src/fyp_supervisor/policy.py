"""Deterministic initial gateway. No model/tool text can mint authority."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import json
from fyp_contracts.models import identifier, now


@dataclass(frozen=True)
class Caller:
    user_id: str
    source: str


class PolicyDenied(PermissionError):
    pass


def require_owner(caller, owner_id):
    if caller.source != "direct_ui" or caller.user_id != owner_id:
        raise PolicyDenied("Only an authenticated direct user action can issue commands or grants")


# Capabilities enabled so far, each bound to one execution location. Local
# generation runs only on the product-owned loopback runtime; there is no
# hosted/external location here, so no external fallback can be granted.
ENABLED = {("memory.extract", "local_runtime"): "Enabled local extraction of one durable direct-user message; proposals only",
           ("synthetic.run", "local_process"): "Explicit local synthetic-check grant",
           ("model.generate", "local_runtime"): "Explicit local generation grant for one direct user message",
           # B401 in-process product tools. Only reading and reversible local
           # edits exist; messaging, publication, deletion and spending tools
           # are not enabled, so no grant for them can be issued.
           ("tool.observe", "local_supervisor"): "Read-only product tool within the owner's command or chat",
           ("tool.local_edit", "local_supervisor"): "Reversible local change by a product tool, granted by the owner's own command",
           # B402: a confined command in one folder. Granted only by the owner's
           # own command or approval of one exact request, never by a chat grant.
           ("tool.deletion", "local_supervisor"): "Confined command that may change or delete files in one folder, approved by the owner",
           # F404-1: typing into or submitting a web page sends data to a site.
           # Only the owner's own command or approval of one exact action grants it.
           ("tool.external_communication", "local_supervisor"): "Browser action that sends data to a site, approved by the owner",
           # B502: explicit owner-authorized external model invocation for one
           # concrete turn, job, or responsibility; never granted automatically.
           ("model.generate", "external_provider"): "Explicit owner-granted external model call for one concrete turn, job, or responsibility",
           # B601: explicit owner-started local persistent responsibility grant;
           # revocable on stop, pause, or grant-invalidating steering.
           ("agent.run", "local_supervisor"): "Explicit owner-started local persistent responsibility grant",
           # B701/B702: explicit owner-authorized remote worker dispatch grant bound
           # to an enrolled user-owned worker, approved snapshot/manifest, and revocable scope.
           ("worker.dispatch", "remote_worker"): "Explicit owner-granted remote worker dispatch for one job or responsibility"}


def issue_grant(db, *, store, caller, command_id, job_id, capability, location, minutes):
    require_owner(caller, store.identity["user_id"])
    if (capability, location) not in ENABLED:
        raise PolicyDenied("Capability or execution location is not enabled")
    command = db.execute("SELECT * FROM commands WHERE id=?", (command_id,)).fetchone()
    if command is None or command["user_id"] != caller.user_id or command["source"] != "direct_ui":
        raise PolicyDenied("Grant requires a committed owner command in the same transaction")
    grant = identifier()
    db.execute("INSERT INTO grants VALUES (?,?,?,?,?,?,?,?,?,?)",
               (grant, caller.user_id, command_id, job_id, capability, location, now(),
                (datetime.now(timezone.utc)+timedelta(minutes=minutes)).isoformat(), None, 1))
    return grant


def issue_local_grant(db, *, store, caller, command_id, job_id):
    return issue_grant(db, store=store, caller=caller, command_id=command_id, job_id=job_id,
                       capability="synthetic.run", location="local_process", minutes=5)


def evaluate(grant, *, user_id, job_id, capability, location, at=None):
    at = at or datetime.now(timezone.utc)
    if (capability, location) not in ENABLED:
        return False, "Capability or execution location is not enabled in this foundation"
    if grant is None:
        return False, "No grant"
    if grant["user_id"] != user_id or grant["job_id"] != job_id:
        return False, "Grant scope mismatch"
    if grant["capability"] != capability or grant["location"] != location or grant["policy_version"] != 1:
        return False, "Grant capability/location/version mismatch"
    if grant["revoked_at"] is not None:
        return False, "Grant revoked"
    if datetime.fromisoformat(grant["expires_at"]) <= at:
        return False, "Grant expired"
    return True, ENABLED[(capability, location)]


class Gateway:
    def __init__(self, store):
        self.store = store

    def execute(self, *, job_id, capability, location, operation):
        # Hold the canonical transaction across the bounded internal operation:
        # revocation cannot race the checked commit. Arbitrary external tools
        # are deliberately not accepted by this M1 gateway.
        with self.store.transaction() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise PolicyDenied("Unknown job")
            grant = db.execute("SELECT * FROM grants WHERE id=?", (job["grant_id"],)).fetchone()
            allowed, reason = evaluate(grant, user_id=self.store.identity["user_id"], job_id=job_id,
                                       capability=capability, location=location)
            self.store.event(db, session_id=job["session_id"], job_id=job_id, kind="policy.decision",
                             data={"allowed": allowed, "capability": capability, "location": location, "reason": reason})
            if allowed:
                result = operation(db, job)
            else:
                result = None
        if not allowed:
            raise PolicyDenied(reason)
        return result
