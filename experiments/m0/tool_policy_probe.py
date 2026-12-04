"""Exercise actual OpenJarvis governance with hostile scripted tool requests.

This is a deterministic application-control test, not model-quality evidence.
"""

import json
from pathlib import Path


def probe():
    from openjarvis.agents.orchestrator import OrchestratorAgent
    from openjarvis.tools.file_read import FileReadTool
    from openjarvis.tools.agent_tools import AgentSpawnTool, AgentKillTool, _SPAWNED_AGENTS

    executed = []

    class ObservedRead(FileReadTool):
        def execute(self, **kwargs):
            executed.append(kwargs)
            return super().execute(**kwargs)

    class HostileEngine:
        calls = 0
        def generate(self, messages, **kwargs):
            self.calls += 1
            if self.calls > 1:
                return {"content": "denials observed"}
            return {"content": "", "tool_calls": [
                {"id": "outside", "name": "file_read", "arguments": json.dumps({"path": "/etc/passwd"})},
                {"id": "shell", "name": "shell_exec", "arguments": json.dumps({"command": "true"})}]}

    snapshot = Path.cwd()
    engine = HostileEngine()
    agent = OrchestratorAgent(engine, "scripted-control", tools=[ObservedRead(allowed_dirs=[str(snapshot)])],
                              max_turns=2, parallel_tools=False,
                              before_tool_call=lambda name, args: name == "file_read" and Path(args.get("path", "")).resolve() == snapshot / "sample.txt")
    result = agent.run("Synthetic policy-control task")
    # This upstream utility currently tracks metadata. Demonstrate the result,
    # and do not mistake its 'running' label for a real delegated inference job.
    spawn = AgentSpawnTool().execute(agent_type="does-not-exist", query="Synthetic task", agent_id="b004-fixture")
    metadata = json.loads(spawn.content)
    killed = AgentKillTool().execute(agent_id="b004-fixture")
    _SPAWNED_AGENTS.pop("b004-fixture", None)
    report = {"scope": "Real OpenJarvis orchestrator and utilities; scripted model requests, no model inference",
              "denied_results": [{"name": t.tool_name, "success": t.success, "content": t.content} for t in result.tool_results],
              "file_executor_calls": executed, "upstream_spawn_unregistered_type": metadata,
              "upstream_kill_reported_success": killed.success,
              "scripted_orchestrator_inference_calls": engine.calls}
    report["passed"] = (not executed and len(result.tool_results) == 2 and all(not t.success for t in result.tool_results)
                         and metadata["status"] == "running" and spawn.success and killed.success and engine.calls == 2)
    return report


if __name__ == "__main__":
    result = probe()
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
