"""Authenticated workbench HTTP views; runtime and storage stay with owners."""
from __future__ import annotations

import asyncio
import mimetypes
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from companion_v01.channels.desktop.inbound.attachments import desktop_workspace_import_staging_root, safe_workspace_upload_filename
from companion_v01.channels.desktop.workbench.memory_journal import read_card, read_cards, read_sources
from companion_v01.channels.desktop.workbench.memory_scope import JournalReadError, read_conversations
from companion_v01.channels.desktop.workbench.skills import read_skill_catalog
from companion_v01.channels.desktop.workbench.custom_prompts import PromptAccessError, read_custom_prompts, write_custom_prompts
from companion_v01.jobs.store.custom_prompts import PromptConflict
from .desktop_pet import desktop_artifact_file_response


def build_workbench_router(*, service, auth):
    router = APIRouter()

    def authorize(request):
        decision = auth.authorize(request)
        if not decision.ok:
            raise HTTPException(decision.status_code, decision.reason)

    async def payload(request):
        authorize(request)
        try:
            data = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "invalid_json") from exc
        if not isinstance(data, dict):
            raise HTTPException(400, "invalid_payload")
        return data

    async def call(function, *args, **kwargs):
        try:
            result = await asyncio.to_thread(function, *args, **kwargs)
        except PromptAccessError as exc:
            raise HTTPException(exc.status_code, str(exc), headers={"Cache-Control": "no-store"}) from exc
        except PromptConflict as exc:
            raise HTTPException(409, str(exc), headers={"Cache-Control": "no-store"}) from exc
        except JournalReadError as exc:
            raise HTTPException(exc.status_code, exc.reason, headers={"Cache-Control": "no-store"}) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    def scope(data):
        try:
            return service.scope(data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/workbench/bootstrap")
    async def bootstrap(request: Request):
        data = await payload(request)
        try:
            result = await asyncio.to_thread(service.bootstrap, scope(data))
        except ValueError as exc:
            raise HTTPException(409 if str(exc) == "session_character_mismatch" else 400, str(exc)) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.get("/workbench/sessions")
    async def sessions(request: Request, cursor: int = Query(0, ge=0)):
        authorize(request)
        return await call(service.list_sessions, scope(dict(request.query_params)),
                          cursor=cursor)

    @router.post("/workbench/sessions")
    async def create(request: Request):
        data = await payload(request)
        name, request_id = data.get("name"), data.get("request_id")
        if not isinstance(name, str) or not isinstance(request_id, str) or not request_id or len(request_id) > 160:
            raise HTTPException(400, "workbench_name_and_request_id_required")
        project_id, path = data.get("project_id", ""), data.get("path", "")
        if not isinstance(project_id, str) or not isinstance(path, str) or (project_id and path):
            raise HTTPException(400, "workbench_project_invalid")
        return await call(service.projects.create_session, scope(data), name=name, request_id=request_id,
                          project_id=project_id, path=path)

    @router.get("/workbench/model")
    async def model_snapshot(request: Request):
        authorize(request)
        query = request.query_params
        return await call(service.models.snapshot, scope(dict(query)), query.get("agent_id", ""))

    @router.get("/workbench/skills")
    async def skills(request: Request):
        authorize(request)
        query = request.query_params
        return await call(read_skill_catalog, service, scope(dict(query)), query.get("agent_id", ""))

    @router.get("/workbench/custom-prompts")
    async def custom_prompts(request: Request):
        authorize(request)
        return await call(read_custom_prompts, service, dict(request.query_params))

    @router.post("/workbench/custom-prompts")
    async def mutate_custom_prompts(request: Request):
        return await call(write_custom_prompts, service, await payload(request))

    @router.post("/workbench/model/options")
    async def model_options(request: Request):
        data = await payload(request)
        return await call(service.models.options, scope(data), data.get("agent_id", ""))

    @router.post("/workbench/model")
    async def model_select(request: Request):
        data = await payload(request)
        return await call(service.models.select, scope(data), data.get("agent_id", ""),
            model=data.get("model"), expected_revision=data.get("expected_revision"),
            candidate_ref=data.get("candidate_ref", ""))

    @router.get("/workbench/projects")
    async def projects(request: Request, working: bool = False):
        authorize(request)
        query = request.query_params
        return await call(service.projects.list, scope(dict(query)), query.get("agent_id", ""), working=working)

    @router.post("/workbench/projects")
    async def select_project(request: Request):
        data = await payload(request)
        action, project_id, path = data.get("action"), data.get("project_id", ""), data.get("path", "")
        if not all(isinstance(value, str) and "\0" not in value for value in (action, project_id, path)) or len(path)>2048 or len(project_id)>160:
            raise HTTPException(400, "workbench_project_invalid")
        if project_id and path:
            raise HTTPException(400, "workbench_project_invalid")
        return await call(service.projects.select, scope(data), data.get("agent_id", ""),
                          action=action, project_id=project_id, path=path)

    @router.post("/workbench/sessions/{agent_id}/action")
    async def action(agent_id: str, request: Request):
        data = await payload(request)
        return await call(service.sessions.action, scope(data), agent_id,
                          action=data.get("action"), name=data.get("name", ""))

    @router.post("/workbench/messages")
    async def send(request: Request):
        data = await payload(request)
        try:
            result = await service.submit(scope(data), agent_id=data.get("agent_id", ""),
                text=data.get("message"), request_id=data.get("request_id"), attachment_ids=data.get("attachment_ids"),
                requested_skills=data.get("requested_skills"), requested_memories=data.get("requested_memories"),
                voice_output_enabled=data.get("voice_output_enabled"),
                current_visual=data.get("current_visual"), desktop_activity=data.get("desktop_activity"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, status_code=202 if result.get("ok") else 409, headers={"Cache-Control": "no-store"})

    @router.get("/workbench/events")
    async def events(request: Request, after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200),
                     before: int | None = Query(None, gt=0), latest: bool = False, view: str = 'lineage'):
        authorize(request)
        query = request.query_params
        return await call(service.events, scope(dict(query)), query.get("agent_id", ""),
                          after=after, limit=limit, before=before, latest=latest, view=view)

    @router.get("/workbench/state")
    async def state(request: Request):
        authorize(request)
        query = request.query_params
        return await call(service.snapshot, scope(dict(query)), query.get("agent_id", ""))

    @router.get("/workbench/goal")
    async def goal(request: Request):
        authorize(request)
        query = request.query_params
        return await call(service.goals.snapshot, scope(dict(query)), query.get("agent_id", ""))

    @router.post("/workbench/goal")
    async def mutate_goal(request: Request):
        data = await payload(request)
        current, agent_id = scope(data), data.get("agent_id", "")
        changes = data.get("changes")
        if data.get("action") == "create" and changes is None:
            changes = {key: data[key] for key in ("completion_criteria", "progress", "next_step", "checklist") if key in data}
        try:
            result = await asyncio.to_thread(service.goals.mutate, current, agent_id,
                action=data.get("action"), goal_id=data.get("goal_id", ""),
                expected_revision=data.get("expected_revision"), objective=data.get("objective", ""), changes=changes)
            if result.get("ok") and (result.get("goal") or {}).get("status") == "active":
                await service.goals.progress(current, agent_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.get("/workbench/questions")
    async def questions(request: Request, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        authorize(request)
        query = request.query_params
        return await call(service.questions, scope(dict(query)), query.get("agent_id", ""), offset=offset, limit=limit)

    @router.post("/workbench/questions/answer")
    async def answer_question(request: Request):
        data = await payload(request)
        try:
            result = await service.answer_question(scope(data), data.get("agent_id", ""),
                question_id=data.get("question_id"), expected_revision=data.get("expected_revision"),
                selected=data.get("selected", []), custom=data.get("custom", ""), answer_id=data.get("answer_id"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, status_code=202 if result.get("ok") else 409,
                            headers={"Cache-Control": "no-store"})

    @router.get("/workbench/branches")
    async def branches(request: Request):
        authorize(request)
        query = request.query_params
        return await call(service.branches.list, scope(dict(query)), query.get("agent_id", ""))

    @router.post("/workbench/branches")
    async def create_branch(request: Request):
        data = await payload(request)
        try:
            if data.get('mode') == 'fork_after':
                if 'text' in data:
                    raise ValueError('branch_fork_text_forbidden')
                result = await asyncio.to_thread(service.branches.fork_after,scope(data),agent_id=data.get('agent_id',''),
                    event_id=data.get('event_id'),request_id=data.get('request_id'))
                return JSONResponse(result, status_code=200, headers={'Cache-Control':'no-store'})
            if 'mode' in data:
                raise ValueError('branch_mode_invalid')
            result = await service.branches.create(scope(data), agent_id=data.get("agent_id", ""),
                event_id=data.get("event_id"), text=data.get("text"), request_id=data.get("request_id"))
        except ValueError as exc:
            raise HTTPException(409 if str(exc)=='branch_checkpoint_unavailable' else 400, str(exc)) from exc
        return JSONResponse(result, status_code=202 if result.get("ok") else 409,
                            headers={"Cache-Control": "no-store"})

    @router.get("/workbench/history")
    async def history(request: Request, before: int | None = Query(None, gt=0), limit: int = Query(60, ge=1, le=120),
                      view: str = "preceding"):
        authorize(request)
        query = request.query_params
        return await call(service.history, scope(dict(query)), query.get("agent_id", ""), before=before, limit=limit, view=view)

    @router.get("/workbench/memory/conversations")
    async def memory_conversations(request: Request):
        authorize(request)
        query = request.query_params
        return await call(read_conversations, service, scope(dict(query)), query.get("agent_id", ""))

    @router.get("/workbench/memory/cards")
    async def memory_cards(request: Request, conversation: str | None = None, node_type: str | None = None,
                           date_from: str | None = None, date_to: str | None = None, q: str | None = None,
                           page_size: int | None = None, cursor: str | None = None, match_scope: str = "full"):
        authorize(request)
        query = request.query_params
        return await call(read_cards, service, scope(dict(query)), query.get("agent_id", ""),
                          conversation=conversation, node_type=node_type, date_from=date_from, date_to=date_to,
                          q=q, page_size=page_size, cursor=cursor, match_scope=match_scope)

    @router.get("/workbench/memory/card")
    async def memory_card(request: Request, memory_id: str, conversation: str = "current"):
        authorize(request)
        query = request.query_params
        return await call(read_card, service, scope(dict(query)), query.get("agent_id", ""),
                          conversation=conversation, memory_id=memory_id)

    @router.get("/workbench/memory/sources")
    async def memory_sources(request: Request, memory_id: str, conversation: str = "current",
                             page_size: int | None = None, cursor: str | None = None):
        authorize(request)
        query = request.query_params
        return await call(read_sources, service, scope(dict(query)), query.get("agent_id", ""),
                          conversation=conversation, memory_id=memory_id, page_size=page_size, cursor=cursor)

    @router.get("/workbench/content/{sequence}")
    async def content(sequence: int, request: Request, offset: int = Query(0, ge=0), limit: int = Query(8000, ge=1, le=16000)):
        authorize(request)
        query = request.query_params
        current = scope(dict(query))
        agent_id = query.get("agent_id", "")
        try:
            service.sessions.require(current, agent_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        return await call(service.content, current, agent_id, sequence, offset=offset, limit=limit)

    @router.post("/workbench/stop")
    async def stop(request: Request):
        data = await payload(request)
        try:
            result = await service.stop(scope(data), agent_id=data.get("agent_id", ""), run_id=data.get("run_id", ""),
                expected_execution_epoch=data.get("expected_execution_epoch"), expected_revision=data.get("expected_revision"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.post("/workbench/continue")
    async def continue_run(request: Request):
        data = await payload(request)
        return await call(service.continue_run, scope(data), agent_id=data.get("agent_id", ""),
                          run_id=data.get("run_id", ""),
                          expected_execution_epoch=data.get("expected_execution_epoch"),
                          expected_revision=data.get("expected_revision"), request_id=data.get("request_id"))

    @router.get("/workbench/resources/{handle}")
    async def resource(handle: str, request: Request):
        authorize(request)
        query = request.query_params
        return await call(service.resources.info, scope(dict(query)), query.get("agent_id", ""), handle)

    @router.get("/workbench/resources/{handle}/content")
    async def resource_content(handle: str, request: Request):
        authorize(request)
        query = request.query_params
        try:
            kind, item, path = await asyncio.to_thread(service.resources.resolve, scope(dict(query)), query.get("agent_id", ""), handle)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        response = await desktop_artifact_file_response(engine=service.engine, kind=kind, handle=handle, item=item,
            path=path, media_type=item.get("mime_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream", file_name=path.name)
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'"})
        return response

    @router.post("/workbench/attachments")
    async def attach(request: Request, files: list[UploadFile] = File(default=[]), user_id: str = Form(),
                     real_user_id: str = Form(), character_pack_id: str = Form(), agent_id: str = Form("")):
        authorize(request)
        current = scope(dict(user_id=user_id, real_user_id=real_user_id, character_pack_id=character_pack_id))
        try:
            service.sessions.require(current, agent_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        profile, session = service.material_identity(current, agent_id)
        items, skipped, total = [], [], 0
        try:
            if not files or len(files) > 24:
                raise HTTPException(400, "workbench_file_count_invalid")
            staging = desktop_workspace_import_staging_root(service.engine)
            with tempfile.TemporaryDirectory(prefix="workbench_", dir=staging) as directory:
                for number, upload in enumerate(files):
                    target = Path(directory) / str(number) / safe_workspace_upload_filename(upload.filename)
                    target.parent.mkdir()
                    size = 0
                    with target.open("xb") as output:
                        while chunk := await upload.read(1024 * 1024):
                            size += len(chunk); total += len(chunk)
                            if size > 300 * 1024 * 1024 or total > 600 * 1024 * 1024:
                                raise HTTPException(413, "workbench_upload_too_large")
                            output.write(chunk)
                    result = await asyncio.to_thread(service.engine.import_desktop_pet_local_paths,
                        profile_user_id=profile, session_id=session, paths=[str(target)], recursive=False,
                        max_files=1, character_pack_id=current.character)
                    for item in result.get("items") or []:
                        items.append({key:value for key,value in item.items() if key != "absolute_path"})
                    skipped.extend({"file_name":target.name, "reason":entry.get("reason", "import_failed")} for entry in result.get("skipped") or [])
            return {"ok": bool(items), "items": items, "skipped": skipped}
        finally:
            for upload in files:
                await upload.close()

    @router.get("/workbench/activity/{sequence}")
    async def activity(sequence: int, request: Request):
        authorize(request)
        query = request.query_params
        return await call(service.resources.activity, scope(dict(query)), query.get("agent_id", ""), sequence,
                          cursor=query.get("cursor", ""))

    @router.get("/workbench/diff")
    async def diff(request: Request):
        authorize(request)
        query = request.query_params
        return await call(service.resources.diff, scope(dict(query)), query.get("agent_id", ""))

    return router
