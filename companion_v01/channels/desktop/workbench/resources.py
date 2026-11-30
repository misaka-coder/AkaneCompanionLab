"""Read existing material and execution owners; never accept native file paths."""
from dataclasses import asdict
import codecs
import mimetypes
from pathlib import Path
import subprocess
import threading
import time

from companion_v01.execution.runs.models import ExecutionRunOwner
from companion_v01.execution.runs.feedback import execution_progress
from companion_v01.materials.references.transfer import CANONICAL_ARTIFACT_PREFIXES, LEGACY_ATTACHMENT_PREFIXES


class WorkbenchResources:
    def __init__(self, service):
        self.service = service
        self.engine = service.engine

    def resolve(self, scope, agent_id, handle):
        self.service.sessions.require(scope, agent_id)
        if not isinstance(handle, str) or len(handle) > 120 or not handle or any(c in handle for c in "/\\\0"):
            raise ValueError("material_handle_invalid")
        kind = "generated" if handle.startswith("gen_") else "attachment" if handle.startswith(
            (*CANONICAL_ARTIFACT_PREFIXES, *LEGACY_ATTACHMENT_PREFIXES)) else ""
        if not kind:
            raise ValueError("material_handle_invalid")
        resolver = (self.engine.resolve_desktop_pet_generated_file if kind == "generated"
                    else self.engine.resolve_desktop_pet_attachment_file)
        profile, session = self.service.material_identity(scope, agent_id)
        result = resolver(profile_user_id=profile, session_id=session, target=handle)
        if result is None:
            raise ValueError("material_unavailable")
        item, path = result
        if handle != item.get("generated_handle" if kind == "generated" else "attachment_handle"):
            raise ValueError("material_unavailable")
        if kind == "attachment" and (item.get("detail") or {}).get("character_pack_id", "") != scope.character:
            raise ValueError("material_unavailable")
        return kind, item, Path(path)

    def info(self, scope, agent_id, handle):
        kind, item, path = self.resolve(scope, agent_id, handle)
        mime = item.get("mime_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        name = item.get("origin_name") or item.get("output_title") or path.name
        if path.suffix and not str(name).lower().endswith(path.suffix.lower()):
            name += path.suffix
        size = path.stat().st_size
        data = {"ok": True, "handle": handle, "item_type": kind, "name": name, "mime_type": mime, "size": size}
        if not mime.startswith(("image/", "audio/", "video/")):
            with path.open("rb") as stream:
                raw = stream.read(256 * 1024 + 1)
            try:
                truncated = len(raw) > 256 * 1024
                decoder = codecs.getincrementaldecoder("utf-8-sig")()
                data.update(text=decoder.decode(raw[:256 * 1024], final=not truncated), truncated=truncated)
            except UnicodeDecodeError:
                data.update(preview_unavailable="non_utf8_or_binary")
        return data

    def activity(self, scope, agent_id, sequence, *, cursor=""):
        page = self.service.events(scope, agent_id, after=sequence - 1, limit=1)
        if not page["events"] or page["events"][0]["sequence"] != sequence:
            raise ValueError("observation_unavailable")
        event = page["events"][0]
        execution = event["data"].get("execution") or {}
        run_id = execution.get("run_id")
        from companion_v01.tools.protocol.names import canonical_tool_name
        if event["type"] != "tool_result" or not run_id or canonical_tool_name(event["data"].get("tool_type")) not in {"run_command", "read_task_output"}:
            raise ValueError("process_observation_required")
        provider = self.engine._build_execution_provider()
        if provider is None:
            return {"ok": False, "reason": "execution_unavailable"}
        # Same desktop ownership as the execution handler; working Agent is a
        # process namespace within its original parent, not another human owner.
        owner = ExecutionRunOwner(scope.profile, scope.session + ("\x1f" + agent_id if agent_id else ""), provider.provider_id)
        status = provider.status(owner=owner, run_id=run_id, cursor=cursor)
        progress = execution_progress(started_at=status.started_at, finished_at=status.finished_at,
            observed_at=time.time(), output_bytes=status.output_bytes, last_output_at=status.last_output_at)
        return {"ok": True, **asdict(status), "progress": progress}

    def diff(self, scope, agent_id):
        self.service.sessions.require(scope, agent_id)
        projects = self.engine._get_project_workspace_service()
        if projects is None:
            return {"ok": False, "reason": "project_workspace_unconfigured"}
        if agent_id:
            state = self.engine.host_subagent_jobs.session(agent_id, owner=scope.owner,
                character_pack_id=scope.character, channel="desktop_pet")
        else:
            state = self.service.snapshot(scope, "")
        context = self.service.projects.snapshot(scope, agent_id, state=state) if agent_id else state["project_context"]
        if state.get("status") in {"running", "queued", "paused"} and not context["running_directory"]:
            return {"ok": False, "reason": "execution_directory_not_observed"}
        if context["error"] and not context["running_directory"]:
            return {"ok": False, "reason": context["error"]}
        root = Path(context["running_directory"] or context["working_directory"])
        # This is a read-only snapshot of the whole selected worktree. Do not
        # attribute another user's or Agent's edits to the selected conversation.
        def git(*args):
            process = subprocess.Popen(["git", "--no-pager", "-c", "core.quotepath=false", "-C", str(root), *args],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            timer = threading.Timer(8, lambda: process.kill() if process.poll() is None else None)
            timer.start()
            try:
                body = process.stdout.read(512 * 1024 + 1)
                process.stdout.close()
                if len(body) > 512 * 1024 and process.poll() is None:
                    process.terminate()
                process.wait(timeout=3)
                return body[:512 * 1024].decode("utf-8", errors="replace"), len(body) > 512 * 1024, process.returncode
            finally:
                timer.cancel()
                if process.poll() is None:
                    process.kill()
                    process.wait()
        summary, truncated, status = git("status", "--short")
        if status:
            return {"ok": False, "reason": "git_workspace_unavailable"}
        unstaged, cut_one, code_one = git("diff", "--no-ext-diff", "--no-color")
        staged, cut_two, code_two = git("diff", "--cached", "--no-ext-diff", "--no-color")
        if (code_one and not cut_one) or (code_two and not cut_two):
            return {"ok": False, "reason": "git_diff_unavailable"}
        return {"ok": True, "source": "current_worktree", "name": root.name,
            "text": summary + "\n未暂存改动\n" + unstaged + "\n已暂存改动\n" + staged,
            "sections": [{"label": "未暂存", "text": unstaged}, {"label": "已暂存", "text": staged},
                         {"label": "工作区状态（含未跟踪文件）", "text": summary}],
            "truncated": truncated or cut_one or cut_two}
