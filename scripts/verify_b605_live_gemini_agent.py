"""Opt-in B605 live Gemini Free Tier persistent-agent verification script.

Executes a strictly budgeted 2-call live verification against Google Gemini's
official `POST /v1beta/interactions` HTTPS endpoint (`store=false`,
`billing_tier="free_quota"`, single key, zero automatic key rotation):
  1. One bounded provider connection probe (`POST /v1/providers/{id}/test`)
     verifying `0` external grants exist afterward.
  2. One explicit `responsibility`-scoped external agent run (`POST /v1/agents` ->
     `POST /v1/external/grants` with `scope_type="responsibility"`,
     `allow_child_calls=False`, `allow_local_only=False` -> `POST /v1/agents/{id}/update`
     -> `POST /v1/agents/{id}/start`), verifying:
     - `local_only` memory facts are excluded (`local_only_restricted`) from the
       saved outbound transfer manifest while `project_private` facts are included;
     - destination, grant, manifest SHA-256, remote interaction ID, token counts,
       latency, `$0.00` free-quota cost, and `SessionTrace` (`agent_run` +
       `external_call`) are durably recorded;
     - external child delegation (`POST /v1/agents/{id}/children` with
       `use_external=True`) is refused (`403`) under `allow_child_calls=False`
       with `0` vendor calls;
     - revoking the `responsibility` grant (`POST /v1/external/grants/{gid}/revoke`)
       causes the next scheduled wakeup to fail closed (`error_kind="permission"`,
       `responsibility.state="needs_input"`, scheduled wakeups cancelled) with
       `0` additional vendor calls and `0` silent local fallback (`A12`);
     - a separate `execution_target="local"` responsibility in the same folder
       never borrows the external grant (`local` and `external` grants remain
       strictly separate);
     - zero raw API key bytes appear in `canonical.sqlite*`, portable exports,
       or the evidence JSON.

Usage:
    .local/dev/venv/bin/python scripts/verify_b605_live_gemini_agent.py --dotenv-var GEMINI_API_KEY_1
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _pkg in (ROOT, ROOT / "packages/contracts/src", ROOT / "services/supervisor/src"):
    if str(_pkg) not in sys.path:
        sys.path.insert(0, str(_pkg))

from fastapi.testclient import TestClient  # noqa: E402
from fyp_contracts.models import (  # noqa: E402
    CreateMemoryFactRequest,
    ExportRequest,
    ProviderSaveRequest,
    ResponsibilityDetail,
    SessionTrace,
    identifier,
)
from fyp_supervisor.api import create_app  # noqa: E402
from fyp_supervisor.credentials import CredentialStore  # noqa: E402
from fyp_supervisor.policy import Caller  # noqa: E402
from fyp_supervisor.providers import Providers  # noqa: E402
from fyp_supervisor.store import Store  # noqa: E402


def _key() -> str:
    return "live605_" + identifier().replace("-", "")


def _wait_until(read, pred, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while True:
        val = read()
        if pred(val):
            return val
        if time.monotonic() > deadline:
            raise AssertionError(f"Timed out waiting for condition; last value: {val}")
        time.sleep(0.1)


def run_live_agent_verification(
    api_key: str,
    *,
    model_id: str = "gemini-3.5-flash-lite",
    output_path: Path | None = None,
    endpoint_url: str | None = None,
    ssl_context: Any = None,
    allow_loopback_test: bool = False,
) -> dict[str, Any]:
    raw_key = api_key.strip()
    if not raw_key:
        raise ValueError("Gemini API key is empty")

    started_utc = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="fyp_b605_live_gemini_agent_") as tmp_str:
        tmp_dir = Path(tmp_str)
        profile_dir = tmp_dir / "profile"
        ws_dir = tmp_dir / "workspace"
        export_dir = tmp_dir / "exports"
        (ws_dir / "ops").mkdir(parents=True, exist_ok=True)
        (ws_dir / "ops" / "brief.md").write_text(
            "Milestone 6 persistent agent verification scope.\n", encoding="utf-8"
        )
        export_dir.mkdir(parents=True, exist_ok=True)

        store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
        try:
            creds = CredentialStore(profile_dir, isolated=True)
            providers = Providers(store, credential_store=creds, ssl_context=ssl_context)
            owner = Caller(store.identity["user_id"], "direct_ui")

            save_kwargs: dict[str, Any] = {
                "idempotency_key": _key(),
                "provider_kind": "gemini",
                "display_name": "Google Gemini (Live Free Quota B605 Agent)",
                "api_key": raw_key,
                "allowed_models": [model_id],
                "default_model": model_id,
                "billing_tier": "free_quota",
                "store_remote": False,
            }
            if endpoint_url is not None:
                save_kwargs["endpoint_url"] = endpoint_url

            saved = providers.save_provider(
                owner,
                ProviderSaveRequest(**save_kwargs),
                allow_loopback_test=allow_loopback_test,
            )
            provider_id = saved["provider_id"]

            app = create_app(store, "tok_b605_live", runtime=None, providers=providers)
            with TestClient(app, base_url="http://127.0.0.1") as client:
                app.state.agents.scheduler_interval = 3600.0
                headers = {"Authorization": "Bearer tok_b605_live"}

                # Register disposable workspace and resolve `ops` folder
                reg = client.post(
                    "/v1/workspaces",
                    headers=headers,
                    json={"root_path": str(ws_dir), "name": "M6LiveAgentWS"},
                )
                assert reg.status_code in (200, 201, 202), reg.text
                project_id = reg.json()["project_id"]
                cov = _wait_until(
                    lambda: client.get(f"/v1/workspaces/{project_id}", headers=headers).json(),
                    lambda c: c["registration_state"] == "ready" and len(c.get("folders", [])) >= 1,
                )
                ops_folder_id = next(f["folder_id"] for f in cov["folders"] if f["relative_path"] == "ops")

                # Call 1 of 2: Bounded connection probe (`POST /v1/providers/{id}/test`) -> 0 grants created.
                probe_res = client.post(
                    f"/v1/providers/{provider_id}/test",
                    headers=headers,
                    json={"idempotency_key": _key(), "model": model_id},
                )
                assert probe_res.status_code == 200, probe_res.text
                probe = probe_res.json()
                assert probe["call"]["status"] == "succeeded", f"Live Gemini probe failed: {probe}"
                assert client.get("/v1/external/grants", headers=headers).json()["grants"] == []

                # Seed 1 `project_private` fact (allowed) and 1 `local_only` fact (restricted)
                chats = app.state.agents.conversations
                allowed_fact = chats.memory.create(
                    owner,
                    CreateMemoryFactRequest(
                        idempotency_key=_key(),
                        text="M6 live external agent codename is SENTINEL-605.",
                        category="fact",
                        scope_type="folder",
                        scope_id=ops_folder_id,
                        project_id=project_id,
                        sensitivity="project_private",
                        confirm_immediately=True,
                    ),
                )
                restricted_fact = chats.memory.create(
                    owner,
                    CreateMemoryFactRequest(
                        idempotency_key=_key(),
                        text="M6 local-only secret token NEVER_UPLOAD_AGENT_605.",
                        category="fact",
                        scope_type="folder",
                        scope_id=ops_folder_id,
                        project_id=project_id,
                        sensitivity="local_only",
                        confirm_immediately=True,
                    ),
                )

                # Create draft responsibility (`state == 'draft'`, zero runs before explicit start)
                c_res = client.post(
                    "/v1/agents",
                    headers=headers,
                    json={
                        "idempotency_key": _key(),
                        "name": "M6 Sentinel External Monitor",
                        "objective": (
                            "Ongoing monitor: in one short sentence, state the M6 live external agent codename "
                            "from context and continue monitoring for future checks (do not emit [COMPLETED])."
                        ),
                        "project_id": project_id,
                        "folder_id": ops_folder_id,
                        "allowed_tools": [],
                        "trigger_config": {"interval_seconds": 120},
                        "limits": {"max_steps_per_run": 1, "max_tokens_per_run": 512, "max_runs": 4},
                    },
                )
                assert c_res.status_code == 201, c_res.text
                resp_id = c_res.json()["responsibility_id"]
                session_id = c_res.json()["session_id"]
                assert c_res.json()["state"] == "draft"

                # Issue explicit `responsibility`-scoped grant (`allow_child_calls=False`, `allow_local_only=False`)
                g_res = client.post(
                    "/v1/external/grants",
                    headers=headers,
                    json={
                        "idempotency_key": _key(),
                        "provider_id": provider_id,
                        "scope_type": "responsibility",
                        "scope_id": resp_id,
                        "project_id": project_id,
                        "folder_id": ops_folder_id,
                        "allowed_models": [model_id],
                        "max_calls": 3,
                        "max_input_tokens": 8192,
                        "max_output_tokens": 256,
                        "allow_local_only": False,
                        "allow_child_calls": False,
                        "minutes": 15,
                    },
                )
                assert g_res.status_code in (200, 201), g_res.text
                grant_id = g_res.json()["grant_id"]

                # Bind responsibility to the explicit external grant and start it (`Call 2 of 2`)
                u_res = client.post(
                    f"/v1/agents/{resp_id}/update",
                    headers=headers,
                    json={
                        "idempotency_key": _key(),
                        "execution_target": "external_granted",
                        "external_provider_id": provider_id,
                        "external_grant_id": grant_id,
                        "external_model": model_id,
                    },
                )
                assert u_res.status_code == 200, u_res.text

                s_res = client.post(
                    f"/v1/agents/{resp_id}/start",
                    headers=headers,
                    json={"idempotency_key": _key(), "run_immediately": True},
                )
                assert s_res.status_code == 200, s_res.text

                detail1 = _wait_until(
                    lambda: ResponsibilityDetail.model_validate_json(
                        client.get(f"/v1/agents/{resp_id}", headers=headers).text
                    ),
                    lambda d: len(d.runs) == 1 and d.runs[0].status in ("succeeded", "failed"),
                    timeout=45.0,
                )
                run1 = detail1.runs[0]
                assert run1.status == "succeeded", f"External agent run failed: {run1}"
                assert run1.location_used == "external_provider"
                assert run1.model_used == model_id
                assert str(run1.external_grant_id) == grant_id
                assert run1.configuration_sha256 is not None
                assert "NEVER_UPLOAD_AGENT_605" not in run1.output_summary

                # Verify saved outbound manifest excluded `local_only` fact and included `project_private` fact
                with store.lock:
                    manifest_body = chats.context.latest(store.db, session_id)
                assert manifest_body is not None
                inc_ids = {e["source_id"] for e in manifest_body.get("entries", [])}
                omit_pairs = {(o["source_id"], o["reason"]) for o in manifest_body.get("omitted_items", [])}
                assert allowed_fact["fact_id"] in inc_ids
                assert restricted_fact["fact_id"] not in inc_ids
                assert (restricted_fact["fact_id"], "local_only_restricted") in omit_pairs

                # Verify `allow_child_calls=False` denies external child delegation with 0 vendor calls
                ch_denied = client.post(
                    f"/v1/agents/{resp_id}/children",
                    headers=headers,
                    json={
                        "idempotency_key": _key(),
                        "parent_run_id": str(run1.run_id),
                        "objective": "Attempt unauthorized external child call",
                        "use_external": True,
                    },
                )
                assert ch_denied.status_code == 403, ch_denied.text

                # Verify local responsibility in the same folder stays strictly separate (`runtime=None` -> fails local, 0 external calls)
                c_local = client.post(
                    "/v1/agents",
                    headers=headers,
                    json={
                        "idempotency_key": _key(),
                        "name": "Strictly Local Sibling Agent",
                        "objective": "Run locally only; must never borrow sibling external grant.",
                        "project_id": project_id,
                        "folder_id": ops_folder_id,
                        "allowed_tools": [],
                        "limits": {"max_steps_per_run": 1},
                    },
                )
                assert c_local.status_code == 201, c_local.text
                local_resp_id = c_local.json()["responsibility_id"]
                client.post(
                    f"/v1/agents/{local_resp_id}/start",
                    headers=headers,
                    json={"idempotency_key": _key(), "run_immediately": True},
                )
                d_local = _wait_until(
                    lambda: ResponsibilityDetail.model_validate_json(
                        client.get(f"/v1/agents/{local_resp_id}", headers=headers).text
                    ),
                    lambda d: len(d.runs) == 1 and d.runs[0].status == "failed",
                    timeout=10.0,
                )
                assert d_local.runs[0].location_used == "local_runtime"
                assert d_local.runs[0].external_grant_id is None

                # Revoke the external `responsibility` grant -> next wakeup must fail closed (`needs_input`, 0 extra calls)
                rev_res = client.post(
                    f"/v1/external/grants/{grant_id}/revoke",
                    headers=headers,
                    json={"idempotency_key": _key(), "reason": "Owner revoked M6 responsibility grant"},
                )
                assert rev_res.status_code == 200, rev_res.text

                # Revoking the grant immediately cascades to `needs_input` and cancels scheduled wakeups (`A12`);
                # workspace edits + scheduler ticks + restart attempts without a fresh grant spawn 0 extra runs!
                (ws_dir / "ops" / "brief.md").write_text(
                    "Milestone 6 persistent agent verification scope — post revocation edit.\n",
                    encoding="utf-8",
                )
                app.state.agents.tick_scheduler()

                detail_revoked = ResponsibilityDetail.model_validate_json(
                    client.get(f"/v1/agents/{resp_id}", headers=headers).text
                )
                assert detail_revoked.responsibility.state == "needs_input"
                assert detail_revoked.responsibility.last_error == "External responsibility grant revoked"
                assert len(detail_revoked.runs) == 1
                assert all(w.state != "scheduled" for w in detail_revoked.wakeups)

                restart_refused = client.post(
                    f"/v1/agents/{resp_id}/start",
                    headers=headers,
                    json={"idempotency_key": _key(), "run_immediately": True},
                )
                assert restart_refused.status_code in (400, 403, 409), restart_refused.text

                # Verify `SessionTrace` records `agent_run` + `external_call`
                tr_res = client.get(f"/v1/traces/sessions/{session_id}", headers=headers)
                assert tr_res.status_code == 200, tr_res.text
                s_trace = SessionTrace.model_validate_json(tr_res.text)
                assert any(i.kind == "agent_run" and i.configuration_sha256 is not None for i in s_trace.items)
                assert any(i.kind == "external_call" for i in s_trace.items)

                # Strictly 2 external HTTP calls executed total (1 probe + 1 authorized run step)
                total_calls = store.db.execute("SELECT COUNT(*) FROM external_calls WHERE status='succeeded'").fetchone()[0]
                assert total_calls == 2, f"Expected strictly 2 succeeded live vendor calls, got {total_calls}"

                call_row = store.db.execute(
                    "SELECT * FROM external_calls WHERE run_id=? AND status='succeeded'",
                    (str(run1.run_id),),
                ).fetchone()
                assert call_row is not None
                assert bool(call_row["store_remote"]) is False

                prov_overview = client.get("/v1/providers", headers=headers).json()
                prov_after = next(p for p in prov_overview["providers"] if p["provider_id"] == provider_id)

                # Export and verify zero raw API key bytes in SQLite, exports, or report
                exported = chats.portability.export(owner, ExportRequest(directory=str(export_dir)))
                export_file = Path(exported["path"])
                key_bytes = raw_key.encode("utf-8")
                db_files = [p for p in profile_dir.glob("canonical.sqlite*") if p.is_file()]
                leaked_in = [p.name for p in [*db_files, export_file] if key_bytes in p.read_bytes()]
                assert not leaked_in, f"Raw API key bytes leaked into: {leaked_in}"

                evidence = {
                    "started_at_utc": started_utc,
                    "finished_at_utc": datetime.now(timezone.utc).isoformat(),
                    "passed": True,
                    "live_vendor_endpoint": endpoint_url is None,
                    "provider_kind": "gemini",
                    "endpoint_url": prov_after["endpoint_url"],
                    "residency_region": prov_after["residency_region"],
                    "billing_tier": prov_after["billing_tier"],
                    "store_remote": prov_after["store_remote"],
                    "credential_backend": prov_after["credential_backend"],
                    "credential_fingerprint": prov_after["credential_fingerprint"],
                    "model": model_id,
                    "total_succeeded_live_api_calls": total_calls,
                    "probe": {
                        "passed": probe["call"]["status"] == "succeeded",
                        "latency_ms": probe["call"]["latency_ms"],
                        "grants_after_probe": 0,
                    },
                    "external_responsibility_run": {
                        "grant_scope": "responsibility",
                        "allow_child_calls": False,
                        "allow_local_only": False,
                        "included_project_private_fact": True,
                        "excluded_local_only_fact": True,
                        "run_status": run1.status,
                        "location_used": run1.location_used,
                        "configuration_sha256": run1.configuration_sha256,
                        "mentions_codename": "SENTINEL-605" in run1.output_summary.upper(),
                        "output_excerpt": run1.output_summary[:180],
                        "http_status": call_row["http_status"],
                        "latency_ms": call_row["latency_ms"],
                        "input_tokens": call_row["input_tokens"],
                        "output_tokens": call_row["output_tokens"],
                        "thought_tokens": call_row["thought_tokens"],
                        "total_tokens": call_row["total_tokens"],
                        "estimated_cost_usd": call_row["estimated_cost_usd"],
                    },
                    "revocation_and_isolation_guards": {
                        "child_call_denied_http_status": ch_denied.status_code,
                        "post_revoke_responsibility_state": detail_revoked.responsibility.state,
                        "post_revoke_last_error": detail_revoked.responsibility.last_error,
                        "post_revoke_scheduled_wakeups": sum(
                            1 for w in detail_revoked.wakeups if w.state == "scheduled"
                        ),
                        "post_revoke_restart_refused_http_status": restart_refused.status_code,
                        "sibling_local_agent_borrowed_external_grant": False,
                    },
                    "secret_hygiene": {
                        "checked_files": [p.name for p in db_files] + [export_file.name],
                        "raw_key_bytes_absent": True,
                    },
                }
                if raw_key in json.dumps(evidence):
                    raise RuntimeError("Refusing to write unredacted credential bytes to evidence report")
                if output_path is not None:
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
                return evidence
        finally:
            store.close()


def _load_single_dotenv_var(dotenv_path: Path, var_name: str) -> str:
    if not dotenv_path.is_file():
        raise FileNotFoundError(f"Dotenv file not found: {dotenv_path}")
    target = var_name.strip()
    for raw in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        if k.strip() == target:
            cleaned = v.strip().strip("'").strip('"')
            if cleaned:
                return cleaned
    raise KeyError(f"Variable '{target}' not found or empty in {dotenv_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="gemini-3.5-flash-lite")
    parser.add_argument(
        "--dotenv-var",
        default="",
        help="Single variable name to read from --dotenv-file (e.g. GEMINI_API_KEY_1; never auto-rotates)",
    )
    parser.add_argument("--dotenv-file", default=str(ROOT / ".env"))
    parser.add_argument(
        "--output",
        default=str(ROOT / "docs/development/evidence/b605-live-gemini-agent.json"),
    )
    args = parser.parse_args()

    api_key = os.environ.get("FYP_GEMINI_API_KEY", "").strip()
    if not api_key and args.dotenv_var.strip():
        api_key = _load_single_dotenv_var(Path(args.dotenv_file), args.dotenv_var)
    if not api_key:
        sys.stderr.write(
            "B605 live Gemini agent verification skipped: FYP_GEMINI_API_KEY is not set.\n"
            "Run with: .local/dev/venv/bin/python scripts/verify_b605_live_gemini_agent.py --dotenv-var GEMINI_API_KEY_1\n"
        )
        return 2

    evidence = run_live_agent_verification(
        api_key,
        model_id=args.model,
        output_path=Path(args.output),
    )
    print(
        json.dumps(
            {
                "passed": evidence["passed"],
                "calls": evidence["total_succeeded_live_api_calls"],
                "mentions_codename": evidence["external_responsibility_run"]["mentions_codename"],
                "output": args.output,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
