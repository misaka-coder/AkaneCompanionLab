"""Actual material ingestion, scoped reads and read-only workspace snapshots."""
import asyncio
import hashlib
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest

from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.execution.runs.models import ExecRunStatus, ExecutionRunOwner
from companion_v01.materials.references.transfer import ArtifactBroker
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from tests.test_desktop_workspace_panel import _make_workspace_engine
from tests import test_workbench_sessions as fixtures


class WorkbenchResourceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WorkbenchSessionTests.asyncSetUp
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    get = fixtures.WorkbenchSessionTests.get
    post = fixtures.WorkbenchSessionTests.post
    wait_for = fixtures.WorkbenchSessionTests.wait_for

    def materials(self):
        real = _make_workspace_engine(self.root / "materials")
        self.engine.store = real.store
        for name in ("import_desktop_pet_local_paths", "resolve_desktop_pet_generated_file", "resolve_desktop_pet_attachment_file"):
            setattr(self.engine, name, getattr(real, name))
        self.engine.artifact_broker = ArtifactBroker(instance_id="test-instance", data_root=self.root)
        return real

    async def upload(self, name="note.md", content=b"# Real file\n", **identity):
        return await self.client.post("/api/bots/one/workbench/attachments", data={**self.identity, **identity},
            files=[("files", (name, content, "text/markdown"))], headers=self.headers)

    async def test_real_upload_scope_content_and_native_hash_headers(self):
        self.materials()
        response = await self.upload()
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["items"][0]
        self.assertNotIn("absolute_path", item)
        handle = item["handle"]
        info = (await self.get("/resources/" + handle)).json()
        self.assertEqual(info["text"], "# Real file\n")
        content = await self.get("/resources/" + handle + "/content")
        self.assertEqual(content.content, b"# Real file\n")
        self.assertEqual(content.headers["x-akane-artifact-instance"], "test-instance")
        self.assertEqual(content.headers["x-akane-artifact-sha256"], hashlib.sha256(content.content).hexdigest())
        for changes in ({"real_user_id":"stranger"}, {"user_id":"elsewhere"}, {"character_pack_id":"other"}):
            rejected = await self.get("/resources/" + handle + "/content", **changes)
            self.assertEqual(rejected.status_code, 404, rejected.text)
        self.assertEqual((await self.get("/resources/latest")).status_code, 400)

    async def test_private_role_and_agent_ingest_use_their_actual_runtime_coordinates(self):
        real = self.materials()
        self.identity["real_user_id"] = "master"
        self.engine.owner_private_policy = OwnerPrivateSessionPolicy(enabled=True, master_qq="123", references=self.refs,
            manager=None, store=real.store)
        self.scope = self.workbench.scope(self.identity)
        role = (await self.upload()).json()["items"][0]
        self.assertEqual(self.workbench.material_identity(self.scope), ("master", "master"))
        self.assertIsNotNone(real.resolve_desktop_pet_attachment_file(profile_user_id="master",session_id="master",target=role["handle"]))
        agent = (await self.post("/sessions",name="开发",request_id="private-agent")).json()["agent_id"]
        work = (await self.upload("work.md",b"work",agent_id=agent)).json()["items"][0]
        self.assertEqual(self.workbench.material_identity(self.scope,agent), ("master","desktop"))
        self.assertEqual((await self.get("/resources/"+work["handle"],agent_id=agent)).json()["text"], "work")
        # Short handles can coincide across material domains; lookup must use
        # the original domain, never search another domain as a fallback.
        self.assertEqual((await self.get("/resources/"+role["handle"])).json()["text"], "# Real file\n")
        rejected = await self.upload(agent_id="unknown")
        self.assertEqual(rejected.status_code,400)

    async def test_installed_image_plugin_file_is_read_from_parent_materials_after_workbench_delivery(self):
        from companion_v01.agent.contracts import AgentSessionScope
        from companion_v01.channels.desktop.delivery.material_files import DesktopMaterialFilesMixin
        from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
        from companion_v01.jobs.results import _artifact_references
        from companion_v01.tools.contracts import ToolExecutionContext
        from akane_plugin import PluginConnectionResult
        from tests.image_plugin_harness import ImageHarness, CAPABILITY_ID
        from tests.dependency_supply_fixture import wheelhouse_for_plugins
        from plugins.akane_image_generation.tests.test_client import server, picture, encoded

        image = picture()
        with server({"body": {"data": [{"b64_json": encoded(image)}]}}) as (url, calls, *_):
            async def connection(_name, *, invocation):
                return PluginConnectionResult(True, "configured", base_url=url, api_key="fixture-key",
                    model="fixture-image", options={"allow_loopback_http": True, "transient_retry_count": 0})

            harness = await ImageHarness(self.root / "image-plugin", SimpleNamespace(resolve=connection),
                dependency_wheelhouse=wheelhouse_for_plugins("akane_image_generation")).start()
            try:
                await harness.install()
                self.assertTrue(harness.approve_test_profile()["ok"])
                self.materials()
                self.engine.store = harness.files.store
                self.engine._get_generated_file_service = lambda: harness.files
                self.engine.resolve_desktop_pet_generated_file = (
                    DesktopMaterialFilesMixin.resolve_desktop_pet_generated_file.__get__(self.engine))
                self.identity["user_id"] = "session"
                self.scope = self.workbench.scope(self.identity)
                agent = (await self.post("/sessions", name="生图核验", request_id="image-scope")).json()["agent_id"]

                def decoy(profile, session, title):
                    path = harness.files.allocate_output_path(profile_user_id=profile, session_id=session,
                        title=title, output_format="md", timestamp=1)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("old unrelated document", encoding="utf-8")
                    return harness.files.register_generated_artifact(profile_user_id=profile, session_id=session,
                        output_path=path, output_title=title, output_format="md", mime_type="text/markdown",
                        content_card={}, summary="fixture", created_by_tool="fixture", timestamp=1)

                parent = decoy("owner", "session", "sample")
                internal = decoy(agent, agent, "agent-memory-decoy")
                self.assertEqual(parent["generated_handle"], internal["generated_handle"])
                scope = AgentSessionScope(agent, "生图核验", "owner", "session", "cecilia")
                handler = harness.handlers()[CAPABILITY_ID]
                result = await asyncio.to_thread(handler.execute,
                    call=handler.normalize_call({"type": CAPABILITY_ID, "prompt": "fixture image", "send_to_user": True}),
                    context=ToolExecutionContext("owner", "session", 1, {}, client_mode="desktop_pet", agent_session=scope))
                self.assertEqual(result.state_updates["adapter_capability_status"], "ok", result)
                refs = _artifact_references(result)
                self.assertEqual(len(refs), 1)
                self.assertNotEqual(refs[0]["handle"], parent["generated_handle"])
                ready = next(event for event in result.stream_events if event["type"] == "generated_file_ready")
                sender = build_workbench_reply_sender(self.workbench)
                receipt = sender(delivery_context={"profile": "owner", "session": "session", "character": "cecilia",
                    "_agent_id": agent, "_agent_run_id": "image-run", "_agent_run_epoch": 1},
                    text="", deliveries=refs, status="running", prior_delivery={},
                    stream_event={**ready, "delivery_sequence": 1})
                self.assertTrue(receipt["ok"], receipt)
                events = (await self.get("/events", agent_id=agent)).json()["events"]
                file = next(event for event in events if event["type"] == "file_ready")
                handle = file["data"]["handle"]
                info = await self.get("/resources/" + handle, agent_id=agent)
                self.assertEqual(info.status_code, 200, info.text)
                self.assertEqual(info.json()["mime_type"], "image/png")
                content = await self.get("/resources/" + handle + "/content", agent_id=agent)
                self.assertEqual(content.status_code, 200, content.text[:100] if content.status_code != 200 else "")
                self.assertEqual(content.content, image)
                self.assertEqual(content.headers["x-akane-artifact-sha256"], hashlib.sha256(image).hexdigest())
                self.assertEqual(len(calls), 1)
                self.assertNotIn("absolute_path", str(events))
                self.assertEqual((await self.get("/resources/" + handle, agent_id=agent,
                    real_user_id="stranger")).status_code, 400)
            finally:
                await harness.close()

    async def test_large_utf8_preview_is_bounded_and_binary_is_explicitly_unavailable(self):
        self.materials()
        body = "汉字".encode() * 50000
        item = (await self.upload("large.md",body)).json()["items"][0]
        data = (await self.get("/resources/"+item["handle"])).json()
        self.assertTrue(data["truncated"])
        self.assertLess(len(data["text"].encode()),len(body))
        item = (await self.upload("unicode.txt","中文".encode("utf-16"))).json()["items"][0]
        data = (await self.get("/resources/"+item["handle"])).json()
        self.assertEqual(data["preview_unavailable"], "non_utf8_or_binary")

    async def test_table_preview_is_bounded_and_binary_formats_do_not_emit_pseudo_source(self):
        self.materials()
        async def preview(name, mime, data):
            result = await self.client.post("/api/bots/one/workbench/attachments", data=self.identity,
                files=[("files", (name, data, mime))], headers=self.headers)
            self.assertEqual(result.status_code, 200, result.text)
            handle = result.json()["items"][0]["handle"]
            return (await self.get("/resources/" + handle)).json()

        table = await preview("sheet.csv", "text/csv", b'\xef\xbb\xbf"a,b","one\r\ntwo",=3\r\n' + (b'x' * 640 + b',v' * 30 + b'\r\n') * 105)
        self.assertTrue(table["truncated"])
        self.assertEqual(len(table["table_rows"]), 100)
        self.assertEqual(table["table_rows"][0], ["a,b", "one\r\ntwo", "=3"])
        self.assertEqual(len(table["table_rows"][1]), 24)
        self.assertEqual(len(table["table_rows"][1][0]), 512)
        self.assertNotIn("text", table)
        pdf = await preview("example.pdf", "application/pdf", b"%PDF-1.4\n%%EOF")
        self.assertNotIn("text", pdf)
        # Unknown formats can be generated artifacts even when upload policy rejects them.
        from companion_v01.channels.desktop.workbench.file_preview import inline_preview
        unknown_path = self.root / 'unknown.blob'
        unknown_path.write_bytes(b'ASCII but not code')
        unknown = inline_preview(unknown_path, unknown_path.name, 'application/octet-stream')
        self.assertEqual(unknown["preview_unavailable"], "unsupported_format")
        self.assertNotIn("text", unknown)
        binary = await preview("bad.csv", "text/csv", b"1,2\x00secret")
        self.assertEqual(binary["preview_unavailable"], "non_utf8_or_binary")

    async def test_history_boundary_keeps_legacy_readable_without_repeating_new_replies(self):
        self.materials()
        attachment = (await self.upload()).json()["items"][0]
        store = self.engine.store
        store.ensure_session(profile_user_id="owner",session_id="desktop",character_pack_id="cecilia")
        for source in ("old-1","old-2"):
            store.add_message(profile_user_id="owner",session_id="desktop",character_pack_id="cecilia",role="user",content=source,timestamp=1,source_id=source,
                memory_metadata={"current_attachment_ids": [attachment["attachment_id"]]})
        await self.get("/sessions")
        store.add_message(profile_user_id="owner",session_id="desktop",character_pack_id="cecilia",role="assistant",content="new-reply",timestamp=2,source_id="new")
        data = (await self.get("/history")).json()
        self.assertEqual([m["content"] for m in data["messages"]],["old-1","old-2"])
        self.assertEqual(data["messages"][0]["attachments"][0]["handle"],attachment["handle"])
        self.assertEqual((await self.get("/resources/"+attachment["handle"])).json()["text"],"# Real file\n")
        again = (await self.get("/history",before=99999)).json()
        self.assertEqual(again["messages"],data["messages"])

    async def test_latest_and_earlier_observation_pages_are_scoped_and_ascending(self):
        for number in range(210):
            self.workbench.record(self.scope,"","long",str(number),"tool_result",{"number":number})
        recent=(await self.get("/events",latest=True,limit=100)).json()
        self.assertEqual([e["data"]["number"] for e in recent["events"]],list(range(110,210)))
        older=(await self.get("/events",before=recent["previous_cursor"],limit=100)).json()
        self.assertEqual([e["data"]["number"] for e in older["events"]],list(range(10,110)))
        self.assertTrue(older["has_more"])

    async def test_activity_uses_original_execution_owner_and_cannot_read_other_agent(self):
        agent=(await self.post("/sessions",name="开发",request_id="proc-agent")).json()["agent_id"]
        observed=[]
        def status(**kwargs):
            observed.append(kwargs)
            return ExecRunStatus("completed","exec-original",exit_code=0,tail="real output",next_cursor="2",
                started_at=1000, finished_at=1120, output_bytes=11, last_output_at=1100)
        self.engine._build_execution_provider=lambda:SimpleNamespace(provider_id="local",status=status)
        record=self.workbench.record(self.scope,agent,"run","result","tool_result",{
            "tool_type":"run_command","execution":{"run_id":"exec-original"}})
        seq=record["sequence"]
        data=(await self.get(f"/activity/{seq}",agent_id=agent,cursor="1")).json()
        self.assertEqual(data["tail"],"real output")
        self.assertEqual(data["progress"], {"elapsed_seconds":120,"output_bytes":11,"output_idle_seconds":20})
        self.assertEqual(observed[0]["owner"],ExecutionRunOwner("owner","desktop\x1f"+agent,"local"))
        self.assertEqual((await self.get(f"/activity/{seq}")).status_code,400)
        self.assertEqual(len(observed),1)

    async def test_current_git_diff_uses_agent_selected_project_and_preserves_worktree(self):
        projects=ProjectWorkspaceService(store=self.engine.store,execution_workspace_root=self.root/"execution")
        self.engine._get_project_workspace_service=lambda:projects
        agent=(await self.post("/sessions",name="开发",request_id="diff-agent")).json()["agent_id"]
        scope=projects.scope_for(profile_user_id="owner",session_id="desktop",client_mode="desktop_pet").for_agent(agent)
        project=projects.create(scope=scope,display_name="测试项目")
        root=projects.output_directory(scope=scope,cwd="alias:project")
        subprocess.run(["git","init",str(root)],check=True,capture_output=True)
        tracked=root/"中文.py"
        tracked.write_text("before\n",encoding="utf-8")
        subprocess.run(["git","-C",str(root),"add","中文.py"],check=True,capture_output=True)
        subprocess.run(["git","-C",str(root),"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                        "commit","-m","fixture baseline"],check=True,capture_output=True)
        tracked.write_text("staged\n",encoding="utf-8")
        subprocess.run(["git","-C",str(root),"add","中文.py"],check=True,capture_output=True)
        tracked.write_text("unstaged\n",encoding="utf-8")
        (root/"real.txt").write_text("changed",encoding="utf-8")
        data=(await self.get("/diff",agent_id=agent)).json()
        self.assertTrue(data["ok"],data)
        self.assertEqual(data["source"],"current_worktree")
        self.assertIn("real.txt",data["text"])
        sections={item["label"]:item["text"] for item in data["sections"]}
        self.assertIn("+unstaged",sections["未暂存"])
        self.assertNotIn("+staged",sections["未暂存"])
        self.assertIn("+staged",sections["已暂存"])
        self.assertIn("中文.py",sections["已暂存"])
        self.assertEqual(tracked.read_text(),"unstaged\n")
        self.assertTrue((root/"real.txt").exists())
