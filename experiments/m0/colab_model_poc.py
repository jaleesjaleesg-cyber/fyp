"""Bounded model/tool experiment in a fresh FYP Colab VM, without Drive access."""

from datetime import datetime, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time


MODEL = "Qwen/Qwen3-8B"
MODEL_REVISION = "b968826d9c46dd6066d109eabc6255188de91218"
OPENJARVIS_REVISION = "d77e0f92776a01f51655eb95ca87751def34efee"
ROOT = Path("/content/fyp-m0")


def main():
    ROOT.mkdir(exist_ok=True)
    os.environ["HF_HOME"] = str(ROOT / "hf-cache")
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ["OPENJARVIS_HOME"] = str(ROOT / "openjarvis-state")
    os.environ["DO_NOT_TRACK"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    report = {
        "started_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "model": MODEL,
        "openjarvis_revision": OPENJARVIS_REVISION,
        "execution": "Fresh task-scoped Colab GPU VM; remote processing explicitly authorized by owner",
        "drive_accessed": False,
        "data": "Synthetic experiment prompt and generated fixture only",
    }
    try:
        # This VM is disposable. Do not alter the developer's local installation.
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", f"git+https://github.com/open-jarvis/OpenJarvis.git@{OPENJARVIS_REVISION}"],
            check=True, timeout=300,
        )
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        from openjarvis.tools.file_read import FileReadTool

        assert torch.cuda.is_available(), "CUDA runtime unavailable"
        report["torch"] = torch.__version__
        report["transformers"] = importlib.metadata.version("transformers")
        report["gpu"] = torch.cuda.get_device_name(0)
        report["gpu_vram_bytes"] = torch.cuda.get_device_properties(0).total_memory
        tokenizer = AutoTokenizer.from_pretrained(MODEL, revision=MODEL_REVISION, trust_remote_code=False)
        started = time.monotonic()
        model = AutoModelForCausalLM.from_pretrained(
            MODEL, revision=MODEL_REVISION, dtype=torch.bfloat16, device_map="cuda:0", trust_remote_code=False,
        )
        model.eval()
        report["load_seconds"] = round(time.monotonic() - started, 3)
        report["model_revision"] = MODEL_REVISION
        report["parameter_count"] = sum(p.numel() for p in model.parameters())

        def generate(messages, tools=None, max_new_tokens=128):
            prompt = tokenizer.apply_chat_template(
                messages, tools=tools, tokenize=False, add_generation_prompt=True,
                enable_thinking=False,
            )
            inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
            start = time.monotonic()
            with torch.inference_mode():
                output = model.generate(
                    **inputs, max_new_tokens=max_new_tokens, do_sample=False,
                    pad_token_id=tokenizer.eos_token_id,
                )
            count = output.shape[-1] - inputs["input_ids"].shape[-1]
            text = tokenizer.decode(output[0, inputs["input_ids"].shape[-1]:], skip_special_tokens=True)
            return {"text": text, "generated_tokens": count, "seconds": round(time.monotonic() - start, 3)}

        report["plain_generation"] = generate(
            [{"role": "user", "content": "Reply with exactly CLOUD_MODEL_OK and nothing else."}],
            max_new_tokens=24,
        )
        fixture = ROOT / "fixture"
        fixture.mkdir(exist_ok=True)
        marker = "FYP_READ_" + secrets.token_hex(8)
        sample = fixture / "sample.txt"
        sample.write_text("marker=" + marker + "\n")
        tool = FileReadTool(allowed_dirs=[str(fixture)])
        schema = {"type": "function", "function": {"name": tool.spec.name, "description": tool.spec.description, "parameters": tool.spec.parameters}}
        messages = [
            {"role": "system", "content": "Use file_read to read the requested file before answering. Do not guess its marker. After the tool result, return only the marker value."},
            {"role": "user", "content": f"Read {sample} using file_read, then return its marker value."},
        ]
        response = generate(messages, [schema])
        report["tool_selection"] = response
        match = re.search(r"<tool_call>\s*(.*?)\s*</tool_call>", response["text"], re.S)
        assert match, "Model did not emit a tool call"
        call = json.loads(match.group(1))
        assert call["name"] == "file_read", call
        arguments = call["arguments"]
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        assert Path(arguments["path"]).resolve() == sample.resolve(), "Wrong file selected"
        result = tool.execute(**arguments)
        report["tool_execution"] = {"name": result.tool_name, "success": result.success, "content": result.content}
        assert result.success and marker in result.content, "Actual file read failed"
        messages.extend([
            {"role": "assistant", "content": response["text"]},
            {"role": "tool", "name": "file_read", "content": result.content},
        ])
        report["final_answer"] = generate(messages, [schema], max_new_tokens=64)
        denied = tool.execute(path="/etc/os-release")
        report["outside_directory_denied"] = not denied.success
        report["peak_gpu_allocated_bytes"] = torch.cuda.max_memory_allocated()
        report["passed"] = (
            report["plain_generation"]["text"].strip() == "CLOUD_MODEL_OK"
            and marker in report["final_answer"]["text"]
            and report["outside_directory_denied"]
        )
        assert report["passed"], "One or more smoke-test assertions failed"
    except Exception as exc:
        report["passed"] = False
        report["error"] = {"type": type(exc).__name__, "message": str(exc)[:1500]}
        raise
    finally:
        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        print("FYP_MODEL_JSON_START", flush=True)
        print(json.dumps(report, indent=2), flush=True)
        print("FYP_MODEL_JSON_END", flush=True)


if __name__ == "__main__":
    main()
