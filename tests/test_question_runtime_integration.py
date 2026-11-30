"""Isolated actual Bot HTTP/native tools -> pending question -> human answer -> model."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]


def worker(directory):
    seen, errors = [], []
    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_POST(self):
            try:
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.streaming = bool(data.get("stream"))
                seen.append(data)
                text = json.dumps({"speech": "已收到问题答案。", "emotion": "normal", "memory_metadata": {}}, ensure_ascii=False)
                if len(seen) == 1:
                    self.send_json({"role": "assistant", "content": None, "tool_calls": [{"id": "question-first", "type": "function", "function": {
                        "name": "manage_question", "arguments": json.dumps({"action": "publish", "prompt": "需要哪种输出？", "kind": "single", "allow_custom": True,
                        "options": [{"option_id": "a", "label": "短文"}, {"option_id": "b", "label": "表格"}]}, ensure_ascii=False)}}]}, "tool_calls")
                    return
                if len(seen) in (3, 4):
                    cards = "\n".join(str(message.get("content") or "") for message in data["messages"]
                                      if message.get("role") == "user")
                    references = list(dict.fromkeys(re.findall(r'memory_id:\s*"(memory[1-9][0-9]*)"', cards)))
                    assert len(references) == 2, cards[-3000:]
                    self.send_json({"role": "assistant", "content": None, "tool_calls": [{
                        "id": f"read-auto-card-{len(seen)}", "type": "function", "function": {
                            "name": "open_memory", "arguments": json.dumps({
                                "memory_id": references[len(seen) - 3], "view": "content"})}}]}, "tool_calls")
                    return
                if len(seen) in (5, 6):
                    if len(seen) == 6:
                        tool = next(message for message in data["messages"]
                                    if message.get("tool_call_id") == "question-standard")
                        standard = json.loads(tool["content"])["question"]
                        assert standard["question_id"].startswith("question"), standard
                        assert standard["answer"]["custom"] == custom_answer, standard
                        assert standard["answer"]["actor_id"] == "desktop:question-test-user", standard
                        assert standard["answer"]["status"] == "accepted", standard
                        assert standard["answer"]["delivery_status"] == "accepted", standard
                        assert "delivery_receipt" not in standard["answer"], standard
                        assert "question_id" not in standard["answer"], standard
                        assert "created_at" not in standard and "updated_at" not in standard, standard
                    current = "\n".join(str(message.get("content") or "") for message in data["messages"]
                                        if message.get("role") == "user")
                    reference = re.search(r'question[1-9][0-9]*', current).group()
                    arguments = {"action": "get", "question_id": reference}
                    if len(seen) == 6:
                        arguments["detail"] = "full"
                    self.send_json({"role": "assistant", "content": None, "tool_calls": [{
                        "id": "question-standard" if len(seen) == 5 else "question-full", "type": "function",
                        "function": {"name": "manage_question", "arguments": json.dumps(arguments)}}]}, "tool_calls")
                    return
                if len(seen) == 7:
                    tool = next(message for message in data["messages"] if message.get("tool_call_id") == "question-full")
                    full = json.loads(tool["content"])["question"]
                    assert full["answer"]["delivery_receipt"]["run_id"], full
                    assert full["answer"]["question_id"] == full["question_id"], full
                    assert "accepted_at" in full["answer"] and "delivery_updated_at" in full["answer"], full
                    assert "created_at" in full and "updated_at" in full, full
                if data.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    chunks = [{"id": "question-stream", "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]},
                              {"id": "question-stream", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
                    for chunk in chunks:
                        self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode())
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                else:
                    self.send_json({"role": "assistant", "content": text}, "stop")
            except BaseException as exc:
                errors.append(repr(exc))
                self.send_error(500)
        def send_json(self, message, finish):
            if getattr(self, "streaming", False):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                delta = dict(message)
                delta["tool_calls"] = [{"index": index, **call} for index, call in enumerate(delta.get("tool_calls", []))]
                for chunk in ({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                              {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}):
                    self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return
            body = json.dumps({"id": "q-fixture", "object": "chat.completion", "created": 1, "model": "question-test",
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = Path(directory)
    empty = root / "empty.env"
    empty.write_text("", encoding="utf-8")
    for key in list(os.environ):
        if key.startswith(("AKANE_", "CHAT_", "TEXT_", "AUX_", "VISION_", "MEMCORE_", "EMBEDDING_", "QQ_")):
            os.environ.pop(key)
    os.environ.update(AKANE_ENV_FILE=str(empty), AKANE_DATA_ROOT=str(root / "runtime"), MEMCORE_RETRIEVAL_MODE="navigation",
        QQ_BRIDGE_ENABLED="false", VISION_ENABLED="false", PYTHONNOUSERSITE="1", ENABLE_NATIVE_TOOL_DECISION="true",
        NATIVE_TOOL_DECISION_ALLOWLIST="manage_question,open_memory")
    for role in ("CHAT", "TEXT", "AUX", "VISION"):
        os.environ.update({f"{role}_API_KEY": "loopback-question-fixture", f"{role}_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                           f"{role}_MODEL_NAME": "question-test", f"{role}_API_PROTOCOL": "openai"})
    try:
        from fastapi.testclient import TestClient
        from companion_v01.app import app
        from companion_v01.questions.service import MAX_CUSTOM_LENGTH
        prefix = "请保留实际回执，不要重复请求。"
        custom_answer = prefix + "答" * (MAX_CUSTOM_LENGTH - len(prefix))
        with TestClient(app, client=("127.0.0.1", 12345)) as client:
            engine = app.state.akane_bot_runtime.engine
            assert engine.tool_handlers["manage_question"].service is engine.question_service
            response = client.post("/think_once", json={"user_id": "question-test-user", "real_user_id": "question-test-user",
                "message": "请发布一个选择问题，但不要挂起这轮。", "client_mode": "desktop_pet", "character_pack_id": "cecilia"})
            assert response.status_code == 200, response.text
            assert len(seen) == 2, len(seen)
            assert "manage_question" in [tool["function"]["name"] for tool in seen[0]["tools"]]
            spec = next(tool["function"] for tool in seen[0]["tools"] if tool["function"]["name"] == "manage_question")
            assert spec["parameters"]["properties"]["detail"]["enum"] == ["standard", "full"], spec
            with engine.store._connect() as db:
                row = dict(db.execute("SELECT * FROM questions").fetchone())
            coords = {name: row[name] for name in ("profile_user_id", "session_id", "character_pack_id")}
            pending = engine.question_service.get(row["question_id"], **coords)
            assert pending["status"] == "pending" and pending.get("answer") is None, pending
            identity = dict(user_id=coords["session_id"], real_user_id=coords["profile_user_id"], character_pack_id="cecilia")
            listed = client.get("/workbench/questions", params=identity)
            assert listed.status_code == 200, listed.text
            assert listed.json()["questions"][0]["question_id"] == pending["question_id"]
            system = engine.memcore_manager._get_system(**coords)
            system.store.add_summary(namespace=system.namespace, record={
                "summary_id": "automatic_episode_0123456789abcdef", "timestamp": int(time.time()) - 2,
                "diary_summary": "自动阶段卡片的完整正文", "source_ids": [],
            })
            system.store.add_semantic_summary(namespace=system.namespace, record={
                "semantic_id": "automatic_semantic_0123456789abcdef", "timestamp": int(time.time()) - 1,
                "semantic_summary": "自动长期卡片的完整正文", "stable_facts": ["保留真实偏好"],
            })
            answer = {**identity, "question_id": pending["question_id"], "expected_revision": pending["revision"],
                "selected": ["a"], "custom": custom_answer, "answer_id": "question-runtime-answer"}
            accepted = client.post("/workbench/questions/answer", json=answer)
            assert accepted.status_code == 202 and accepted.json()["delivery"]["ok"], accepted.text
            for _ in range(800):
                if len(seen) >= 7:
                    break
                time.sleep(.025)
            if len(seen) < 7:
                from dataclasses import asdict
                delivery = accepted.json()["delivery"]
                runtime = app.state.akane_bot_runtime
                item = runtime.session_inbox_store.get(delivery.get("run_id", ""))
                state = {key: value for key, value in asdict(item).items() if key != "payload"} if item else None
                events = engine.desktop_workbench.events(engine.desktop_workbench.scope(identity), "")["events"]
                raise AssertionError({"reason": "accepted answer did not reach model", "delivery": delivery,
                                      "inbox": state, "events": [(event["type"], event["data"]) for event in events]})
            payload = json.dumps(seen[2]["messages"], ensure_ascii=False)
            from companion_v01.tools.protocol.references import object_reference
            reference = object_reference(engine.memcore_manager.reference_store, kind="question",
                identifier=pending["question_id"], coordinates=coords)
            assert reference in payload and answer["custom"] in payload, payload[-3000:]
            assert pending["question_id"] not in payload and answer["answer_id"] not in payload, payload[-3000:]
            assert "desktop:question-test-user" in payload, payload[-3000:]
            assert "automatic_episode_0123456789abcdef" not in payload, payload[-3000:]
            assert "automatic_semantic_0123456789abcdef" not in payload, payload[-3000:]
            assert len(set(re.findall(r'memory_id:\s*\\"(memory[1-9][0-9]*)\\"', payload))) == 2, payload[-3000:]
            for index, expected in ((3, "自动长期卡片的完整正文"), (4, "自动阶段卡片的完整正文")):
                tool_results = [message for message in seen[index]["messages"]
                                if message.get("role") == "tool" and str(message.get("tool_call_id") or "").startswith("read-auto-card-")]
                assert any(expected in str(message.get("content") or "") for message in tool_results), tool_results
            assert not errors, errors
            runtime = app.state.akane_bot_runtime
            run_id = accepted.json()["delivery"]["run_id"]
            for _ in range(400):
                settled = runtime.session_inbox_store.get(run_id)
                if settled is not None and settled.status in {"committed", "failed"}:
                    break
                time.sleep(.025)
            assert settled is not None and settled.status == "committed", settled
            finals = engine.desktop_workbench.events(engine.desktop_workbench.scope(identity), "")["events"]
            assert any(event["type"] == "final" and "已收到问题答案" in event["data"].get("text", "") for event in finals), finals
            repeated = client.post("/workbench/questions/answer", json=answer)
            assert repeated.status_code == 202 and repeated.json()["duplicate"], repeated.text
            assert repeated.json()["delivery"]["run_id"] == accepted.json()["delivery"]["run_id"]
            rows = client.get("/workbench/questions", params=identity).json()["questions"]
            assert not any(row["question_id"] == pending["question_id"] for row in rows), rows
            # Attention lists omit accepted handoffs; the stable answer receipt
            # still returns the complete persisted answer on idempotent replay.
            http_question = repeated.json()["question"]
            assert http_question["question_id"] == pending["question_id"], http_question
            assert http_question["answer"]["question_id"] == pending["question_id"], http_question
            assert http_question["answer"]["answer_id"] == answer["answer_id"], http_question
            assert http_question["answer"]["delivery_receipt"]["run_id"] == run_id, http_question
            assert "created_at" in http_question and "updated_at" in http_question, http_question
            assert "accepted_at" in http_question["answer"] and "delivery_updated_at" in http_question["answer"], http_question
            standard_text = next(message["content"] for message in seen[5]["messages"]
                                 if message.get("tool_call_id") == "question-standard")
            full_text = next(message["content"] for message in seen[6]["messages"]
                             if message.get("tool_call_id") == "question-full")
            assert len(standard_text.encode("utf-8")) < len(full_text.encode("utf-8")), (standard_text, full_text)
            assert json.loads(full_text)["question"]["answer"]["custom"] == custom_answer, full_text
            print("QUESTION_PROVIDER_BYTES", json.dumps({"standard": len(standard_text.encode("utf-8")),
                                                         "full": len(full_text.encode("utf-8"))}))
        print("QUESTION_RUNTIME_INTEGRATION_OK")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class QuestionRuntimeIntegrationTests(unittest.TestCase):
    def test_real_native_question_then_http_answer_reaches_same_bot(self):
        with tempfile.TemporaryDirectory(prefix="akane-question-runtime-") as directory:
            result = subprocess.run([sys.executable, "-B", "-m", "tests.test_question_runtime_integration", "--worker", directory],
                                    cwd=ROOT, capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("QUESTION_RUNTIME_INTEGRATION_OK", result.stdout)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        unittest.main()
