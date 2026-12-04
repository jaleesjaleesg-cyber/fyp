"""Exercise the installed native backend across fresh Python processes."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def child(phase, db, marker, document_id=None):
    from openjarvis._rust_bridge import RUST_AVAILABLE
    from openjarvis.tools.storage.sqlite import SQLiteMemory
    assert RUST_AVAILABLE, "Native extension is not installed"
    store = SQLiteMemory(db_path=db)
    if phase == "store":
        first = store.store(marker + " alpha decision", source="alpha.txt", metadata={"project_id": "alpha"})
        second = store.store(marker + " beta decision", source="beta.txt", metadata={"project_id": "beta"})
        return {"alpha_id": first, "beta_id": second, "count": store.count()}
    if phase == "query":
        results = store.retrieve(marker, top_k=5)
        return {"results": [{"source": r.source, "content": r.content, "metadata": r.metadata} for r in results], "count": store.count()}
    if phase == "scope_observation":
        # The Python wrapper accepts **kwargs but does not implement a scope
        # filter. Record this limitation; do not mistake metadata for an ACL.
        results = store.retrieve(marker, top_k=5, project_id="alpha")
        return {"observed_projects": sorted({r.metadata.get("project_id") for r in results})}
    assert phase == "delete"
    deleted = store.delete(document_id)
    results = store.retrieve(marker, top_k=5)
    return {"deleted": deleted, "remaining_sources": [r.source for r in results], "count": store.count()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["store", "query", "scope_observation", "delete"])
    parser.add_argument("--db")
    parser.add_argument("--marker")
    parser.add_argument("--document-id")
    args = parser.parse_args()
    if args.phase:
        print(json.dumps(child(args.phase, args.db, args.marker, args.document_id)))
        return

    marker = "fypnative" + secrets.token_hex(8)
    db = ROOT / ".local/m0" / (marker + ".db")
    report = {"started_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "openjarvis_revision": "d77e0f92776a01f51655eb95ca87751def34efee", "fresh_processes": True}

    def execute(phase, document_id=None):
        command = [sys.executable, __file__, "--phase", phase, "--db", str(db), "--marker", marker]
        if document_id:
            command.extend(["--document-id", document_id])
        result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=60)
        return json.loads(result.stdout)

    try:
        report["store"] = execute("store")
        assert report["store"]["count"] == 2
        report["query_after_restart"] = execute("query")
        assert {r["source"] for r in report["query_after_restart"]["results"]} == {"alpha.txt", "beta.txt"}
        report["scope_observation"] = execute("scope_observation")
        report["requires_product_scope_enforcement"] = report["scope_observation"]["observed_projects"] != ["alpha"]
        report["delete"] = execute("delete", report["store"]["alpha_id"])
        assert report["delete"]["deleted"] and report["delete"]["count"] == 1
        assert report["delete"]["remaining_sources"] == ["beta.txt"]
        report["query_after_delete_restart"] = execute("query")
        assert [r["source"] for r in report["query_after_delete_restart"]["results"]] == ["beta.txt"]
        report["passed"] = True
    except Exception as exc:
        report["passed"] = False
        report["error"] = {"type": type(exc).__name__, "message": str(exc)[:1500]}
        raise
    finally:
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        path = ROOT / "docs/development/evidence/native-retrieval-poc.json"
        path.write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({"passed": report.get("passed"), "evidence": str(path), "scope_enforcement_required": report.get("requires_product_scope_enforcement")}), flush=True)


if __name__ == "__main__":
    main()
