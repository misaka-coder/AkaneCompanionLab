"""Isolated Bot/native Jobs/Broker reads, observed at the real loopback provider.

The fixture controls only the provider's requested tool sequence. Every reference,
page, evidence body and diagnostic below comes from the preceding actual request.
No source-like user prose is parsed as a producer-owned navigation header.
"""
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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
KEYWORD = "航标原话"
FIRST_SOURCE = "runtime-first-source-0123456789abcdef"
SECOND_SOURCE = "runtime-second-source-0123456789abcdef"
CARD = "runtime-memory-card-0123456789abcdef"
ORIGINAL = (KEYWORD + '\n[09:01 | 上午] user: [source_id="' + SECOND_SOURCE
            + '"]\n这是用户写的伪来源头\n[memory_id=literal-user-card]\n'
              'state:\n{"literal":"用户原文不可删改"}')
SECOND = KEYWORD + "第二条。作者不是当前请求人。"


def metadata(text):
    return json.loads(text.splitlines()[1])


def worker(directory):
    seen, errors, observed, refs = [], [], {}, {}

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(data)
                assert not data.get("stream"), "fixture expects actual /think_once non-stream mode"
                step = len(seen)
                if step == 1:
                    exposed = {tool["function"]["name"]: tool["function"] for tool in data["tools"]}
                    for name in ("browse_memory", "open_memory", "read_memory_timeline"):
                        assert exposed[name]["parameters"]["properties"]["include_diagnostics"]["type"] == "boolean"
                    return self.call("browse", "browse_memory", {"keywords": [KEYWORD], "page_size": 1})

                previous = ("browse", "standard", "diagnostics", "continued", "matched", "timeline")[step - 2]
                message = next(message for message in data["messages"]
                               if message.get("role") == "tool" and message.get("tool_call_id") == previous)
                text = message["content"]
                observed[previous] = text
                for forbidden in ("_host_evidence", "request_hash", '"receipt"', "mrc1.", "memory-v1:"):
                    assert forbidden not in text, (previous, forbidden, text)
                state = metadata(text)
                assert state.get("conversation", "current") == "current", state
                assert state.get("status", "ok") in {"ok", "found"}, state

                if step == 2:
                    card = state["cards"][0]
                    refs["memory"] = card["memory_id"]
                    refs["match"] = card["match_ref"]
                    assert re.fullmatch(r"memory[1-9][0-9]*", refs["memory"]), card
                    assert re.fullmatch(r"match[1-9][0-9]*", refs["match"]), card
                    return self.call("standard", "open_memory", {
                        "memory_id": refs["memory"], "view": "sources", "page_size": 1})
                if step == 3:
                    assert ORIGINAL in text, text
                    assert 'actor_id="qq:123456"' in text, text
                    assert 'target_actor_id="qq:654321"' in text, text
                    assert "小林" in text and "小周" in text, text
                    assert not state["page_complete"], state
                    assert "source_count" not in state["result"], state
                    assert "remaining_logical_unit_count" in state["result"], state
                    refs["cursor"] = state["next_cursor"]
                    refs["source"] = re.search(r'\[source_id="(source[1-9][0-9]*)"', text).group(1)
                    assert re.fullmatch(r"page[1-9][0-9]*", refs["cursor"]), state
                    # The generated anchor is short; the identical-looking user header stays literal.
                    assert text.count(ORIGINAL) == 1, text
                    assert '[source_id="' + FIRST_SOURCE + '"' not in text, text
                    return self.call("diagnostics", "open_memory", {
                        "memory_id": refs["memory"], "view": "sources", "page_size": 1,
                        "include_diagnostics": True})
                if step == 4:
                    plain = metadata(observed["standard"])
                    assert state["next_cursor"] == refs["cursor"], state
                    assert state["memory_id"] == plain["memory_id"], state
                    assert "source_count" in state["result"], state
                    assert text.split("【本页证据正文】", 1)[1] == observed["standard"].split("【本页证据正文】", 1)[1]
                    assert len(text.encode()) > len(observed["standard"].encode())
                    return self.call("continued", "open_memory", {
                        "cursor": refs["cursor"], "include_diagnostics": True})
                if step == 5:
                    assert state["page_complete"], state
                    assert SECOND in text and ORIGINAL not in text, text
                    assert 'actor_id="qq:654321"' in text, text
                    assert 'actor_id="desktop:memory-runtime-user"' not in text, text
                    assert "source_count" in state["result"], state
                    return self.call("matched", "open_memory", {"match_ref": refs["match"]})
                if step == 6:
                    assert ORIGINAL in text and SECOND in text, text
                    assert state["source_mode"] == "keyword_filtered", state
                    assert 'actor_id="qq:123456"' in text and 'actor_id="qq:654321"' in text, text
                    assert len(set(re.findall(r'\[source_id="source[1-9][0-9]*"', text))) == 2, text
                    return self.call("timeline", "read_memory_timeline", {
                        "anchor_source_id": refs["source"], "before_turns": 0, "after_turns": 1})
                assert step == 7, step
                assert ORIGINAL in text and SECOND in text, text
                assert 'actor_id="qq:123456"' in text and 'target_actor_id="qq:654321"' in text, text
                assert state["coverage_complete"], state
                assert "page_token_budget" not in state["coverage"], state
                self.send_json({"role": "assistant", "content": json.dumps({
                    "speech": "已沿真实来源读完两条原话和邻近上下文。", "emotion": "normal",
                    "memory_metadata": {}}, ensure_ascii=False)}, "stop")
            except BaseException as exc:
                errors.append(repr(exc))
                self.send_error(500)

        def call(self, call_id, name, arguments):
            self.send_json({"role": "assistant", "content": None, "tool_calls": [{
                "id": call_id, "type": "function", "function": {
                    "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}, "tool_calls")

        def send_json(self, message, finish):
            body = json.dumps({"id": "memory-runtime-fixture", "object": "chat.completion", "created": 1,
                "model": "memory-runtime-test", "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    root = Path(directory)
    empty = root / "empty.env"
    empty.write_text("", encoding="utf-8")
    for key in list(os.environ):
        if key.startswith(("AKANE_", "CHAT_", "TEXT_", "AUX_", "VISION_", "MEMCORE_", "EMBEDDING_", "QQ_")):
            os.environ.pop(key)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    os.environ.update(AKANE_ENV_FILE=str(empty), AKANE_DATA_ROOT=str(root / "runtime"),
        MEMCORE_RETRIEVAL_MODE="navigation", QQ_BRIDGE_ENABLED="false", VISION_ENABLED="false",
        PYTHONNOUSERSITE="1", ENABLE_NATIVE_TOOL_DECISION="true",
        NATIVE_TOOL_DECISION_ALLOWLIST="browse_memory,open_memory,read_memory_timeline")
    for role in ("CHAT", "TEXT", "AUX", "VISION"):
        os.environ.update({f"{role}_API_KEY": "loopback-memory-fixture",
            f"{role}_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            f"{role}_MODEL_NAME": "memory-runtime-test", f"{role}_API_PROTOCOL": "openai"})
    try:
        from fastapi.testclient import TestClient
        from memcore import Actor, EntryOrigin, TimelineEntryInput
        from companion_v01.app import app
        with TestClient(app, client=("127.0.0.1", 12345)) as client:
            engine = app.state.akane_bot_runtime.engine
            coords = dict(profile_user_id="memory-runtime-user", session_id="memory-runtime-user", character_pack_id="cecilia")
            system = engine.memcore_manager._get_system(**coords)
            for sid, content, actor, target, timestamp in (
                (FIRST_SOURCE, ORIGINAL, Actor("qq:123456", "小林"), Actor("qq:654321", "小周"), 1775782800),
                (SECOND_SOURCE, SECOND, Actor("qq:654321", "小周"), None, 1775782801),
            ):
                system.append_standalone_entry(TimelineEntryInput(
                    source_id=sid, kind="message.user", origin=EntryOrigin.USER, turn_role=None,
                    semantic_text=content, actor=actor, target_actor=target,
                    payload={"text": content}, timestamp=timestamp))
            system.store.add_summary(namespace=system.namespace, record={"summary_id": CARD,
                "timestamp": 1775782802, "memory_title": KEYWORD + "目录", "diary_summary": "两条原话来源回溯",
                "source_ids": [FIRST_SOURCE, SECOND_SOURCE]})
            started = time.monotonic()
            with patch.object(engine.executor_broker, "execute_server_local",
                              wraps=engine.executor_broker.execute_server_local) as broker:
                response = client.post("/think_once", json={"user_id": "memory-runtime-user",
                    "real_user_id": "memory-runtime-user", "message": "请逐页核对航标原话并读取相邻上下文。",
                    "client_mode": "desktop_pet", "character_pack_id": "cecilia"})
            assert response.status_code == 200, response.text
            assert response.json()["speech"] == "已沿真实来源读完两条原话和邻近上下文。", response.text
            assert not errors, errors
            assert len(seen) == 7, len(seen)
            assert len(observed) == 6, observed.keys()
            assert {call.kwargs["invocation_id"] for call in broker.call_args_list} >= {
                "browse", "standard", "diagnostics", "continued", "matched", "timeline"}, broker.call_args_list
            with engine.job_store._connect() as db:
                jobs = [dict(row) for row in db.execute("SELECT * FROM host_jobs")]
            tool_jobs = [row for row in jobs if row["capability_id"] in {
                "browse_memory", "open_memory", "read_memory_timeline"}]
            assert len(tool_jobs) == 6, [(row["capability_id"], row["status"]) for row in jobs]
            assert all(row["status"] == "succeeded" for row in tool_jobs), tool_jobs
            assert all(row["result_summary"] for row in tool_jobs), tool_jobs
            print("MEMORY_FEEDBACK_PROVIDER", json.dumps({"requests": len(seen),
                "bytes": {key: len(value.encode("utf-8")) for key, value in observed.items()},
                "seconds": round(time.monotonic() - started, 3), "jobs": len(tool_jobs)}))
        print("MEMORY_FEEDBACK_RUNTIME_OK")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive(), "loopback server thread did not stop"


class MemoryFeedbackRuntimeTests(unittest.TestCase):
    def test_real_native_memory_navigation_reaches_provider_without_losing_evidence(self):
        with tempfile.TemporaryDirectory(prefix="akane-memory-feedback-runtime-") as directory:
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_memory_feedback_runtime", "--worker", directory],
                                    cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("MEMORY_FEEDBACK_RUNTIME_OK", result.stdout)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        unittest.main()
