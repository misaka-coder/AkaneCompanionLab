"""Real loopback native tools -> final -> original queues -> next role/Agent turn."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]


def worker(root):
    seen, errors = [], []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(request)
                index = len(seen)
                assert index <= 12, f"unexpected spinning request {index}"
                if index in {1, 4, 6, 8, 11}:
                    names = [item["function"]["name"] for item in request.get("tools", [])]
                    assert "manage_goal" in names, names
                    args = {"action": "create", "objective": "native automatic continuation"}
                    if index in {4, 6, 11}:
                        ids = re.findall(r"\bgoal[1-9][0-9]*\b", json.dumps(request["messages"]))
                        assert ids, json.dumps(request["messages"])[-1800:]
                        args = {"action": "pause", "goal_id": ids[-1], "expected_revision": 3 if index == 6 else 1}
                    message = {"role": "assistant", "content": None, "tool_calls": [
                        {"id": f"auto-{index}", "type": "function", "function": {
                            "name": "manage_goal", "arguments": json.dumps(args)}}]}
                    finish = "tool_calls"
                else:
                    content = json.dumps({"emotion": "normal", "speech": f"自动推进第{index}次。", "memory_metadata": {}}, ensure_ascii=False)
                    message, finish = {"role": "assistant", "content": content}, "stop"
                body = json.dumps({"id": f"auto-response-{index}", "object": "chat.completion", "created": 1,
                    "model": "auto-smoke", "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40}}, ensure_ascii=False).encode()
                streaming = request.get("stream") is True
                if streaming:
                    delta = dict(message)
                    if delta.get("tool_calls"):
                        delta["tool_calls"] = [{"index": index, **call} for index, call in enumerate(delta["tool_calls"])]
                    chunk = {"id": f"auto-stream-{index}", "object": "chat.completion.chunk", "created": 1,
                        "model": "auto-smoke", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    body = ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\ndata: [DONE]\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except BaseException as exc:
                errors.append(repr(exc))
                self.send_error(500)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = Path(root)
    empty = root / "empty.env"
    empty.write_text("", encoding="utf-8")
    for name in list(os.environ):
        if name.startswith(("AKANE_", "CHAT_", "TEXT_", "AUX_", "VISION_", "MEMCORE_", "EMBEDDING_", "QQ_")):
            os.environ.pop(name)
    os.environ.update(AKANE_ENV_FILE=str(empty), AKANE_DATA_ROOT=str(root / "runtime"),
        MEMCORE_RETRIEVAL_MODE="navigation", QQ_BRIDGE_ENABLED="false", VISION_ENABLED="false",
        PYTHONNOUSERSITE="1", ENABLE_NATIVE_TOOL_DECISION="true", NATIVE_TOOL_DECISION_ALLOWLIST="manage_goal")
    for role in ("CHAT", "TEXT", "AUX", "VISION"):
        os.environ.update({f"{role}_API_KEY": "loopback-auto-fixture", f"{role}_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                           f"{role}_MODEL_NAME": "auto-smoke", f"{role}_API_PROTOCOL": "openai"})
    try:
        from fastapi.testclient import TestClient
        from companion_v01.app import app
        with TestClient(app, client=("127.0.0.1", 23456)) as client:
            import logging
            logging.getLogger("httpx").setLevel(logging.WARNING)
            engine = app.state.akane_bot_runtime.engine
            arm_observations = []
            real_arm = engine.goal_continuation.arm
            def observe_arm(*, context, goal):
                result = real_arm(context=context, goal=goal)
                arm_observations.append({"consumer": context.result_consumer,
                    "actor": context.request_context.get("actor_stable_id"),
                    "issued": context.request_context.get("_turn_control_id"),
                    "active": engine.turn_coordinator.active_token(context.memory_coordinates["profile_user_id"], context.memory_coordinates["session_id"]),
                    "result": result})
                return result
            engine.goal_continuation.arm = observe_arm
            coordinates = {"user_id": "auto-smoke", "real_user_id": "auto-smoke", "character_pack_id": "cecilia"}
            assert client.get("/workbench/sessions", params=coordinates).status_code == 200

            def wait_goal(agent_id="", revision=2, request_count=5):
                deadline = time.monotonic() + 35
                last = None
                while time.monotonic() < deadline:
                    response = client.get("/workbench/goal", params={**coordinates, "agent_id": agent_id})
                    assert response.status_code == 200, response.text
                    last = response.json()
                    goal = last.get("goal") or {}
                    if goal.get("status") == "paused" and goal.get("revision") == revision and len(seen) >= request_count:
                        return last
                    time.sleep(.04)
                raise AssertionError((last, len(seen), errors, arm_observations))

            response = client.post("/think_once", json={**coordinates, "message": "请建目标并持续推进直到需要暂停。", "client_mode": "desktop_pet"})
            assert response.status_code == 200, response.text
            if not any(item["result"].get("armed") for item in arm_observations):
                raise AssertionError(arm_observations)
            result = wait_goal()
            assert not result["execution"]["armed"], result
            # Request 3 is a successful final WITHOUT revision change. Request 4
            # must still occur automatically; no artificial no-progress gate.
            assert len(seen) == 5, (len(seen), errors)
            automatic = json.dumps(seen[2]["messages"], ensure_ascii=False)
            assert "host.goals" in automatic and "goal.continue" in automatic, automatic[-2000:]
            assert '"boot"' not in automatic and '"nonce"' not in automatic

            # Explicit idle UI resume must dispatch one real original-queue turn.
            goal = result["goal"]
            response = client.post("/workbench/goal", json={**coordinates, "action": "resume", "goal_id": goal["goal_id"], "expected_revision": 2})
            assert response.status_code == 200, response.text
            result = wait_goal(revision=4, request_count=7)
            assert not result["execution"]["armed"]

            # Inject the actual nonfatal receipt at the first child final.
            # The model result, shared turn, Job settlement and continuation are real.
            attach_failure = engine._attach_nonfatal_memcore_failure
            child_warnings = []

            def attach_child_warning(output, failure):
                if len(seen) == 9 and output.get("speech") and not output.get("_transient_final_failure"):
                    attach_failure(output, {"status": "failed", "reason": "input_turn_not_writable"})
                    child_warnings.append(output["_memcore_failure"]["delivery_status"])
                else:
                    attach_failure(output, failure)

            engine._attach_nonfatal_memcore_failure = attach_child_warning
            response = client.post("/workbench/sessions", json={**coordinates, "name": "自动推进测试Agent", "request_id": "auto-register"})
            assert response.status_code == 200, response.text
            agent_id = response.json()["agent_id"]
            response = client.post("/workbench/messages", json={**coordinates, "agent_id": agent_id,
                "message": "请建目标并推进直到暂停。", "request_id": "auto-agent-start"})
            assert response.status_code == 202, response.text
            child = wait_goal(agent_id, request_count=12)
            assert not child["execution"]["armed"], child
            assert "model_reply_preserved" in child_warnings, child_warnings
            assert len(seen) == 12, (len(seen), errors)
            assert not errors, errors
            from companion_v01.prompts.context.goals import GOAL_MARKER
            assert GOAL_MARKER not in json.dumps(seen[7]["messages"], ensure_ascii=False)
            automatic_child = [item.get("content") for item in seen[9]["messages"] if isinstance(item.get("content"), str)]
            assert any("agent_sender_id: host.goals" in text for text in automatic_child)
            snapshots = [text for text in automatic_child if GOAL_MARKER in text]
            assert len(snapshots) == 1, len(snapshots)
            assert '"objective": "native automatic continuation"' in snapshots[0], snapshots
            assert '"status": "active"' in snapshots[0], snapshots
            assert not re.search(r"goal_[0-9a-f]{32}", json.dumps([item['messages'] for item in seen])), 'raw goal identity leaked to model'
            with engine.store._connect() as db:
                goals = [dict(row) for row in db.execute("SELECT * FROM goals")]
                inbox = [dict(row) for row in db.execute("SELECT * FROM session_inbox_items WHERE source='desktop_pet'")]
            assert len(goals) == 2, goals
            child_rows = [goal for goal in goals if goal["profile_user_id"] == agent_id]
            assert len(child_rows) == 1 and child_rows[0]["session_id"] == agent_id and child_rows[0]["character_pack_id"] == ""
            assert sum("goal.continue" in item["payload_json"] for item in inbox) >= 3, inbox
            # Allow the final Job and queue settlement to finish, without manually
            # driving after_hold/onidle or issuing another human model turn.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and engine.turn_coordinator.is_busy(agent_id, agent_id):
                time.sleep(.02)
            assert not engine.turn_coordinator.is_busy(agent_id, agent_id)
            assert not engine.goal_continuation.execution_state(profile_user_id=agent_id, session_id=agent_id, character_pack_id="")["armed"]
        print("GOAL_CONTINUATION_INTEGRATION_OK")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class GoalContinuationIntegrationTests(unittest.TestCase):
    def test_real_native_tool_final_original_queues_and_idle_resume(self):
        with tempfile.TemporaryDirectory(prefix="akane-goal-auto-") as directory:
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_goal_continuation_integration", "--worker", directory],
                cwd=ROOT, capture_output=True, text=True, timeout=180)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("GOAL_CONTINUATION_INTEGRATION_OK", result.stdout)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        unittest.main()
