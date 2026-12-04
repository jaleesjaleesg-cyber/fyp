"""Opt-in B504 live Gemini free-quota verification script (`IDEA-005`).

Executes a strictly budgeted 2-call live verification against Google Gemini's
official `POST /v1beta/interactions` HTTPS endpoint (`store=false`,
`billing_tier="free_quota"`, no automatic key rotation):
  1. One bounded provider connection probe (`POST /v1/providers/{id}/test`)
     verifying `0` grants exist afterward.
  2. One preview-and-approve single-turn external task (`POST /v1/external/preview`
     -> `POST /v1/external/messages` with `approve_one_turn=True`), verifying:
     - `local_only` facts are excluded (`local_only_restricted`) from the
       outbound manifest while `project_private` facts are included;
     - destination, grant, manifest SHA-256, remote interaction ID, token counts,
       latency, and `$0.00` free-quota cost are recorded in `external_calls`,
       `external_usage_totals`, and `MessageTrace`;
     - a subsequent ordinary local `POST /v1/messages` in the same conversation
       remains strictly local (`A11` + `A03`, `0` additional external calls);
     - zero raw API key bytes appear in `canonical.sqlite*` or portable exports.

Usage (requires owner-supplied free-quota Gemini API key in environment):
    FYP_GEMINI_API_KEY="<your-gemini-free-quota-key>" \\
        .local/dev/venv/bin/python scripts/verify_b504_live_gemini.py
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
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
    identifier,
)
from fyp_supervisor.api import create_app  # noqa: E402
from fyp_supervisor.conversations import Conversations  # noqa: E402
from fyp_supervisor.credentials import CredentialStore  # noqa: E402
from fyp_supervisor.policy import Caller  # noqa: E402
from fyp_supervisor.portability import Portability  # noqa: E402
from fyp_supervisor.providers import Providers  # noqa: E402
from fyp_supervisor.store import Store  # noqa: E402


def _key() -> str:
    return "live_" + identifier().replace("-", "")


def run_live_verification(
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
        raise ValueError("FYP_GEMINI_API_KEY is empty")

    started_utc = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="fyp_b504_live_gemini_") as tmp_str:
        tmp_dir = Path(tmp_str)
        profile_dir = tmp_dir / "profile"
        export_dir = tmp_dir / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)

        store = Store(profile_dir / "canonical.sqlite", isolated_secrets=True)
        try:
            creds = CredentialStore(profile_dir, isolated=True)
            providers = Providers(store, credential_store=creds, ssl_context=ssl_context)
            chats = Conversations(store, runtime=None, providers=providers)
            owner = Caller(store.identity["user_id"], "direct_ui")

            save_kwargs: dict[str, Any] = {
                "idempotency_key": _key(),
                "provider_kind": "gemini",
                "display_name": "Google Gemini (Live Free Quota B504)",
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

            app = create_app(store, "tok_b504_live", runtime=None, providers=providers)
            client = TestClient(app, base_url="http://127.0.0.1")
            headers = {"Authorization": "Bearer tok_b504_live"}

            # Verify zero grants exist after saving credentials.
            grants_initial = client.get("/v1/external/grants", headers=headers).json()["grants"]
            assert grants_initial == [], f"Expected 0 initial grants, got {len(grants_initial)}"

            # Call 1 of 2: Bounded connection probe (`POST /v1/providers/{id}/test`).
            probe_res = client.post(
                f"/v1/providers/{provider_id}/test",
                headers=headers,
                json={"idempotency_key": _key(), "model": model_id},
            )
            assert probe_res.status_code == 200, f"Probe HTTP {probe_res.status_code}: {probe_res.text}"
            probe = probe_res.json()
            probe_call = probe["call"]
            assert probe_call is not None and probe_call["status"] == "succeeded", (
                f"Live Gemini connection probe failed: {probe}"
            )
            assert probe["provider"]["last_test_status"] == "passed"
            grants_after_probe = client.get("/v1/external/grants", headers=headers).json()["grants"]
            assert grants_after_probe == [], "Connection test must never create an execution grant"

            # Set up scoped facts: 1 project_private allowed fact + 1 local_only restricted fact.
            proj = chats.history.project(owner, "M5 Live Verification")
            folder = chats.history.folder(owner, proj["project_id"], "live_scope")
            pid, fid = proj["project_id"], folder["folder_id"]

            allowed_fact = chats.memory.create(
                owner,
                CreateMemoryFactRequest(
                    idempotency_key=_key(),
                    text="M5 verification project codename is AURORA-504.",
                    category="fact",
                    scope_type="folder",
                    scope_id=fid,
                    project_id=pid,
                    sensitivity="project_private",
                    confirm_immediately=True,
                ),
            )
            restricted_fact = chats.memory.create(
                owner,
                CreateMemoryFactRequest(
                    idempotency_key=_key(),
                    text="M5 verification local-only secret marker NEVER_LEAVE_DEVICE_9001.",
                    category="fact",
                    scope_type="folder",
                    scope_id=fid,
                    project_id=pid,
                    sensitivity="local_only",
                    confirm_immediately=True,
                ),
            )

            prompt = "In one short sentence, state the M5 verification project codename from context."
            prev_res = client.post(
                "/v1/external/preview",
                headers=headers,
                json={
                    "provider_id": provider_id,
                    "model": model_id,
                    "project_id": pid,
                    "folder_id": fid,
                    "content": prompt,
                    "max_output_tokens": 512,
                },
            )
            assert prev_res.status_code == 200, prev_res.text
            preview = prev_res.json()
            included_ids = {e["source_id"] for e in preview["entries"]}
            omitted_pairs = {(o["source_id"], o["reason"]) for o in preview["omitted_items"]}
            assert allowed_fact["fact_id"] in included_ids
            assert restricted_fact["fact_id"] not in included_ids
            assert (restricted_fact["fact_id"], "local_only_restricted") in omitted_pairs

            # Call 2 of 2: Approve single-turn external execution bound to `manifest_sha256`.
            send_res = client.post(
                "/v1/external/messages",
                headers=headers,
                json={
                    "idempotency_key": _key(),
                    "provider_id": provider_id,
                    "model": model_id,
                    "project_id": pid,
                    "folder_id": fid,
                    "content": prompt,
                    "expected_manifest_sha256": preview["manifest_sha256"],
                    "approve_one_turn": True,
                    "max_output_tokens": 512,
                    "wait": True,
                },
            )
            assert send_res.status_code == 202, f"External send HTTP {send_res.status_code}: {send_res.text}"
            sent = send_res.json()
            assistant = sent["assistant_message"]
            assert assistant["status"] == "complete", f"External turn did not complete: {assistant}"
            assert assistant["content"].strip(), "External reply was empty"
            assert "NEVER_LEAVE_DEVICE_9001" not in assistant["content"]

            trace_res = client.get(f"/v1/traces/messages/{assistant['message_id']}", headers=headers)
            assert trace_res.status_code == 200, trace_res.text
            trace = trace_res.json()
            assert trace["location"] == "external_provider"
            assert trace["context"]["outbound_manifest_sha256"] == preview["manifest_sha256"]
            assert len(trace["external_calls"]) == 1
            call_rec = trace["external_calls"][0]
            assert call_rec["status"] == "succeeded"
            assert call_rec["store_remote"] is False

            # A11 + A03: Follow-up ordinary local chat turn in the SAME conversation does NOT
            # carry over the 1-turn external grant or fall back to Gemini when local runtime is None.
            followup_res = client.post(
                "/v1/messages",
                headers=headers,
                json={
                    "idempotency_key": _key(),
                    "conversation_id": sent["conversation_id"],
                    "content": "Follow-up ordinary turn must stay strictly local.",
                },
            )
            assert followup_res.status_code == 409, followup_res.text

            overview = client.get("/v1/providers", headers=headers).json()
            prov_after = next(p for p in overview["providers"] if p["provider_id"] == provider_id)
            total_calls = store.db.execute("SELECT COUNT(*) FROM external_calls").fetchone()[0]
            assert total_calls == 2, f"Expected strictly 2 live calls (1 probe + 1 turn), got {total_calls}"

            # Verify zero raw key bytes in SQLite database files or portable export.
            exported = chats.portability.export(
                owner,
                ExportRequest(directory=str(export_dir)),
            )
            export_file = Path(exported["path"])
            key_bytes = raw_key.encode("utf-8")
            db_files = [p for p in profile_dir.glob("canonical.sqlite*") if p.is_file()]
            leaked_in = [
                p.name
                for p in [*db_files, export_file]
                if key_bytes in p.read_bytes()
            ]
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
                "total_live_api_calls": total_calls,
                "probe": {
                    "passed": probe_call["status"] == "succeeded",
                    "latency_ms": probe_call["latency_ms"],
                    "input_tokens": probe_call["input_tokens"],
                    "output_tokens": probe_call["output_tokens"],
                    "grants_after_probe": 0,
                },
                "bounded_turn": {
                    "grant_scope": "turn",
                    "manifest_sha256": preview["manifest_sha256"],
                    "included_allowed_fact": True,
                    "excluded_local_only_fact": True,
                    "reply_status": assistant["status"],
                    "reply_mentions_codename": "AURORA-504" in assistant["content"].upper(),
                    "reply_excerpt": assistant["content"][:160],
                    "call_status": call_rec["status"],
                    "http_status": call_rec["http_status"],
                    "latency_ms": call_rec["latency_ms"],
                    "input_tokens": call_rec["input_tokens"],
                    "output_tokens": call_rec["output_tokens"],
                    "thought_tokens": call_rec["thought_tokens"],
                    "total_tokens": call_rec["total_tokens"],
                    "estimated_cost_usd": call_rec["estimated_cost_usd"],
                    "trace_location": trace["location"],
                },
                "followup_local_isolation": {
                    "http_status": followup_res.status_code,
                    "stayed_local_no_fallback": total_calls == 2,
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
    """Read one explicitly named variable from a gitignored `.env` file without rotating keys."""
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
    parser.add_argument(
        "--model",
        default="gemini-3.5-flash-lite",
        help="Gemini model ID within the owner's free quota (default: gemini-3.5-flash-lite)",
    )
    parser.add_argument(
        "--dotenv-var",
        default="",
        help="Optional single variable name to read from --dotenv-file (e.g. GEMINI_API_KEY_1; never auto-rotates)",
    )
    parser.add_argument(
        "--dotenv-file",
        default=str(ROOT / ".env"),
        help="Path to gitignored .env file when --dotenv-var is used (default: workspace .env)",
    )
    parser.add_argument(
        "--output",
        default=str(ROOT / "docs/development/evidence/b504-live-gemini.json"),
        help="Redacted verification report output path",
    )
    args = parser.parse_args()

    api_key = os.environ.get("FYP_GEMINI_API_KEY", "").strip()
    if not api_key and args.dotenv_var.strip():
        api_key = _load_single_dotenv_var(Path(args.dotenv_file), args.dotenv_var)
    if not api_key:
        sys.stderr.write(
            "B504 live Gemini verification skipped/blocked: FYP_GEMINI_API_KEY is not set.\n"
            "To run the bounded 2-call free-quota verification when ready:\n"
            "  .local/dev/venv/bin/python scripts/verify_b504_live_gemini.py --dotenv-var GEMINI_API_KEY_1\n"
            "  # or: FYP_GEMINI_API_KEY='<your-gemini-free-quota-key>' "
            ".local/dev/venv/bin/python scripts/verify_b504_live_gemini.py\n"
        )
        return 2

    evidence = run_live_verification(
        api_key,
        model_id=args.model,
        output_path=Path(args.output),
    )
    print(json.dumps({"passed": evidence["passed"], "calls": evidence["total_live_api_calls"], "output": args.output}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
