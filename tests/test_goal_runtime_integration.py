"""Isolated HTTP -> native tools -> shared goal Store -> next-turn model input."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]


def worker(root):
    requests_seen = []
    errors = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests_seen.append(payload)
                turn = len(requests_seen)
                if turn <= 2:
                    functions = [item["function"]["name"] for item in payload.get("tools", [])]
                    assert "manage_goal" in functions, functions
                    arguments = {"action": "create", "objective": "目标实链初版"}
                    if turn == 2:
                        match = re.search(r"\bgoal[1-9][0-9]*\b", json.dumps(payload["messages"]))
                        assert match, [(item.get("role"), str(item.get("content"))[-1800:]) for item in payload["messages"][-3:]]
                        arguments = {"action": "update", "goal_id": match.group(), "expected_revision": 1,
                                     "changes": {"objective": "目标实链修订版", "progress": "真实工具已执行"}}
                    message = {"role": "assistant", "content": None, "tool_calls": [
                        {"id": f"goal-call-{turn}", "type": "function", "function": {
                            "name": "manage_goal", "arguments": json.dumps(arguments, ensure_ascii=False)}}]}
                    finish = "tool_calls"
                else:
                    message = {"role": "assistant", "content": json.dumps({
                        "emotion": "normal", "speech": "目标实链验收完成。", "memory_metadata": {}}, ensure_ascii=False)}
                    finish = "stop"
                body = json.dumps({"id": f"goal-response-{turn}", "object": "chat.completion", "created": 1,
                    "model": "goal-smoke", "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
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
        MEMCORE_RETRIEVAL_MODE="navigation", QQ_BRIDGE_ENABLED="false", VISION_ENABLED="false", PYTHONNOUSERSITE="1",
        ENABLE_NATIVE_TOOL_DECISION="true", NATIVE_TOOL_DECISION_ALLOWLIST="manage_goal")
    for role in ("CHAT", "TEXT", "AUX", "VISION"):
        os.environ.update({f"{role}_API_KEY": "loopback-goal-fixture", f"{role}_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                           f"{role}_MODEL_NAME": "goal-smoke", f"{role}_API_PROTOCOL": "openai"})
    try:
        from fastapi.testclient import TestClient
        from companion_v01.app import app
        from companion_v01.prompts.context.goals import GOAL_MARKER
        with TestClient(app, client=("127.0.0.1", 12345)) as client:
            engine = app.state.akane_bot_runtime.engine
            assert engine.tool_handlers["manage_goal"].service is engine.goal_service
            assert engine.goal_service.store is engine.store
            for text in ("建立并修改一个持久目标。", "查看当前目标但不要重新创建。"):
                response = client.post("/think_once", json={"user_id": "goal-smoke-user", "message": text,
                    "client_mode": "desktop_pet", "character_pack_id": "cecilia"})
                assert response.status_code == 200, response.text
                assert "目标实链验收完成" in response.text, response.text
            assert not errors, errors
            assert len(requests_seen) == 4, len(requests_seen)
            # First step precedes goal creation; subsequent steps append one
            # prompt-context:goal entry per content revision without rewriting
            # any previously sent prefix messages.
            assert GOAL_MARKER not in json.dumps(requests_seen[0]["messages"], ensure_ascii=False)
            assert GOAL_MARKER in json.dumps(requests_seen[1]["messages"], ensure_ascii=False)
            assert "目标实链初版" in json.dumps(requests_seen[1]["messages"], ensure_ascii=False)
            assert "目标实链修订版" in json.dumps(requests_seen[2]["messages"], ensure_ascii=False)
            assert requests_seen[1]["messages"][:len(requests_seen[0]["messages"])] == requests_seen[0]["messages"]
            assert requests_seen[2]["messages"][:len(requests_seen[1]["messages"])] == requests_seen[1]["messages"]
            assert requests_seen[0]["tools"] == requests_seen[1]["tools"] == requests_seen[2]["tools"]
            with engine.store._connect() as db:
                rows = [dict(row) for row in db.execute("SELECT * FROM goals")]
            assert len(rows) == 1, rows
            row = rows[0]
            assert row["revision"] == 2 and row["objective"] == "目标实链修订版", row
            last = json.dumps(requests_seen[-1]["messages"], ensure_ascii=False)
            assert GOAL_MARKER in last and "目标实链修订版" in last
            assert last.count(GOAL_MARKER) == json.dumps(requests_seen[2]["messages"], ensure_ascii=False).count(GOAL_MARKER)
            assert 'goal1' in last and row['goal_id'] not in last, last[-3000:]
            scope = {key: row[key] for key in ("profile_user_id", "session_id", "character_pack_id")}
            from companion_v01.goals.service import GoalService
            from companion_v01.store import MemoryStore
            reopened = GoalService(store=MemoryStore(engine.store.base_dir))
            assert reopened.get_current(**scope)["revision"] == 2
            assert reopened.get_revision(row["goal_id"], 1, **scope)["objective"] == "目标实链初版"
            from companion_v01.jobs.store.service import HostJobStore
            from companion_v01.tools.protocol.references import object_reference
            assert object_reference(HostJobStore(engine.store.db_path), kind='goal',
                                    identifier=row['goal_id'], coordinates=scope) == 'goal1'
            print('GOAL_REFERENCE_ID_CHARS', len(row['goal_id']), '->', len('goal1'))
        print("GOAL_RUNTIME_INTEGRATION_OK")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class GoalRuntimeIntegrationTests(unittest.TestCase):
    def test_actual_native_tool_round_and_next_turn_restore(self):
        with tempfile.TemporaryDirectory(prefix="akane-goal-runtime-") as directory:
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_goal_runtime_integration", "--worker", directory],
                cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("GOAL_RUNTIME_INTEGRATION_OK", result.stdout)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        unittest.main()
