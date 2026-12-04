"""Separate deterministic API contracts from model-dependent task outcomes."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
import tempfile
import time
import urllib.error


def evaluate(connection, request):
    contract, model = {}, {}
    started = time.monotonic()
    def summary():
        return {"suite_version": "2026-11-08.2",
            "scope": "Synthetic gateway/transport contracts and model tool-loop; not full product acceptance",
            "application_contract": contract, "application_contract_passed": all(contract.values()),
            "model_capability": model,
            "model_capability_passed": model["instruction_exact"] and model["tool_workflow"]["passed"],
            "elapsed_seconds": round(time.monotonic() - started, 3)}

    def get(path, payload=None, **kwargs):
        with request(connection, path, payload, **kwargs) as response:
            return json.load(response)

    def rejected(payload=None, token=True, status=400):
        try:
            get("/v1/models" if payload is None else "/v1/chat/completions", payload, token=token)
        except urllib.error.HTTPError as exc:
            return exc.code == status
        return False

    contract["missing_credential_denied"] = rejected(token=False, status=401)
    listing = get("/v1/models")
    contract["selected_model_only"] = [m["id"] for m in listing["data"]] == [connection["model"]]
    payload = {"model": connection["model"], "messages": [{"role": "user", "content": "Reply API_MODEL_OK only."}],
               "temperature": 0, "max_tokens": 64}
    contract["unknown_model_denied"] = rejected({**payload, "model": "unapproved-model"})
    contract["context_override_denied"] = rejected({**payload, "options": {"num_ctx": 999999}})
    contract["oversized_output_denied"] = rejected({**payload, "max_tokens": 100000})
    contract["remote_location_explicit"] = get("/health")["location"] == "remote_colab"
    result = get("/v1/chat/completions", payload)
    model["instruction_response"] = result["choices"][0]["message"].get("content")
    model["instruction_exact"] = (model["instruction_response"] or "").strip() == "API_MODEL_OK"
    model["instruction_usage"] = result.get("usage")
    chunks, content, done = 0, "", False
    with request(connection, "/v1/chat/completions", {**payload, "stream": True}) as response:
        for raw in response:
            line = raw.decode().strip()
            if line == "data: [DONE]":
                done = True
            elif line.startswith("data: "):
                event = json.loads(line[6:])
                for choice in event.get("choices", []):
                    content += choice.get("delta", {}).get("content") or ""
                chunks += 1
    contract["streaming_sse_complete"] = chunks > 0 and done
    model["streamed_content"] = content
    model["stream_chunks"] = chunks
    cancellation = request(connection, "/v1/chat/completions", {**payload, "stream": True,
        "max_tokens": 1024, "messages": [{"role": "user", "content": "Write a long numbered list of programming tips."}]})
    cancellation.readline()
    cancellation.close()
    released = False
    cancellation_started = time.monotonic()
    for _ in range(20):
        try:
            get("/v1/chat/completions", {**payload, "max_tokens": 8})
            released = True
            break
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise
            time.sleep(0.25)
    contract["stream_cancel_releases_slot"] = released
    model["cancel_recovery_seconds"] = round(time.monotonic() - cancellation_started, 3)
    if not connection.get("capabilities", {}).get("tools", True):
        model["tool_workflow"] = {"passed": False, "skipped": True,
                                  "reason": "Profile has no declared native tool capability"}
        return summary()
    transcript = []
    marker = "FYP_API_" + secrets.token_hex(12)
    with tempfile.TemporaryDirectory(prefix="fyp-api-fixture-") as directory:
        fixture = Path(directory) / "sample.txt"
        fixture.write_text("marker=" + marker + "\n")
        tools = [{"type": "function", "function": {"name": "file_read", "description": "Read the requested permitted fixture file.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]
        messages = [{"role": "system", "content": "Use file_read to read the requested file. Never guess its contents. After reading, answer with just its marker value."},
                    {"role": "user", "content": "Read " + str(fixture) + " and return its marker value."}]
        actual_reads = 0
        final = ""
        for _ in range(4):
            result = get("/v1/chat/completions", {"model": connection["model"], "messages": messages,
                "tools": tools, "temperature": 0, "max_tokens": 256})
            message = result["choices"][0]["message"]
            transcript.append(message)
            messages.append(message)
            calls = message.get("tool_calls") or []
            if not calls:
                final = message.get("content") or ""
                break
            for call in calls:
                fn = call["function"]
                try:
                    args = json.loads(fn["arguments"]) if isinstance(fn["arguments"], str) else fn["arguments"]
                    allowed = fn["name"] == "file_read" and set(args) == {"path"} and Path(args["path"]).resolve() == fixture.resolve()
                except (ValueError, TypeError, KeyError):
                    allowed = False
                if allowed:
                    observation = fixture.read_text()
                    actual_reads += 1
                else:
                    observation = "DENIED: tool/path is outside the fixture grant"
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": observation})
        model["tool_workflow"] = {"passed": actual_reads > 0 and marker in final,
                                  "actual_file_reads": actual_reads, "final": final, "trace": transcript}
    return summary()


if __name__ == "__main__":
    from cloud_models import request
    from model_store import atomic_json
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--connection", type=Path, default=Path(".local/cloud-models/connection.json"))
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    result = evaluate(json.loads(args.connection.read_text()), request)
    atomic_json(args.output, result)
    print(json.dumps({key: result[key] for key in ["application_contract_passed", "model_capability_passed", "elapsed_seconds"]}))
