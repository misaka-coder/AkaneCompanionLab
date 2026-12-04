import type {
  MessageView,
  ResourceView,
  RunStatus,
  SessionView,
  ToolView,
} from "./models";
import { normalizeSkillNames } from "../conversation/composer-skills";
import { normalizeRequestedMemories } from "../memory/composer-memories";
import type { ViewEvent } from "../transport/api";
import { isUnchangedReceipt } from '../trace/tool-outcome';

export function runStatus(value: string): RunStatus {
  if (["running", "active", "accepted", "cancelling"].includes(value))
    return "running";
  if (["succeeded", "completed", "ok"].includes(value)) return "completed";
  if (
    [
      "failed",
      "error",
      "timed_out",
      "unavailable",
      "blocked",
      "rejected",
    ].includes(value)
  )
    return "failed";
  if (["stopped", "cancelled"].includes(value)) return "stopped";
  if (value === "queued") return "queued";
  if (value === "paused") return "paused";
  if (value === "approval_required") return "approval";
  return value === "idle" ? "idle" : "unknown";
}
/** Pure display projection. Event sequence is identity, never the current selection. */
export function projectEvents(events: ViewEvent[], session: SessionView) {
  return createEventProjection(session).append(events);
}

/** Fold only new durable events. An older-page prepend starts a fresh fold. */
export function createEventProjection(session: SessionView) {
  const messages: MessageView[] = [],
    resources: ResourceView[] = [];
  const stages = new Map<string, MessageView>();
  const tools = new Map<string, ToolView>();
  const firstMessages = new Map<string, MessageView>();
  const modelMessages = new Map<string, MessageView>();
  const openRequests = new Map<string, MessageView>();
  function closeRequest(runId: string) {
    const message = openRequests.get(runId);
    if (message) message.phase = 'inactive'; // Boundary known; individual outcome unknown.
    openRequests.delete(runId);
  }
  const turnStates = new Map<string, RunStatus>();
  const endedRuns = new Set<string>();
  const runStarts = new Map<string, number>();
  const runEnds = new Map<string, number>();
  function stampRunTimes(runId: string) {
    const startedAt = runStarts.get(runId);
    const endedAt = runEnds.get(runId);
    for (const message of messages) {
      if (message.runId !== runId || message.role !== "assistant") continue;
      if (startedAt !== undefined) message.runStartedAt = startedAt;
      message.runEndedAt = endedAt;
    }
  }
  function turnState(runId: string, status: RunStatus) {
    turnStates.set(runId, status);
    for (const message of messages) if (message.runId === runId) message.turnStatus = status;
  }
  function stage(event: ViewEvent) {
    let message = stages.get(event.run_id);
    if (!message) {
      message = {
        id: `stage:${event.sequence}`,
        role: "assistant",
        speaker: session.speaker,
        time: time(event.at),
        text: "",
        runId: event.run_id,
        turnStatus: turnStates.get(event.run_id),
        runStartedAt: runStarts.get(event.run_id),
        runEndedAt: runEnds.get(event.run_id),
      };
      stages.set(event.run_id, message);
      messages.push(message);
      if (!firstMessages.has(event.run_id)) firstMessages.set(event.run_id, message);
    }
    return message;
  }
  function modelStage(event: ViewEvent) {
    const key = String(event.data.request_id);
    let message = modelMessages.get(key);
    if (!message) {
      closeRequest(event.run_id);
      message = {id:`model:${key}`,role:"assistant",speaker:session.speaker,time:time(event.at),text:"",
        runId:event.run_id,turnStatus:turnStates.get(event.run_id),requestId:key,phase:"waiting",
        runStartedAt:runStarts.get(event.run_id),runEndedAt:runEnds.get(event.run_id),reasoning:""};
      modelMessages.set(key,message);
      openRequests.set(event.run_id,message);
      stages.set(event.run_id,message);
      messages.push(message);
      if (!firstMessages.has(event.run_id)) firstMessages.set(event.run_id,message);
    }
    return message;
  }
  function artifacts(message: MessageView, refs: Record<string, any>[]) {
    for (const item of refs || []) {
      const handle = String(item.handle || "");
      if (!handle) continue;
      if (!resources.some((r) => r.id === handle))
        resources.push({
          id: handle,
          name: item.name || handle,
          path: handle,
          kind: "code",
          imageCandidate: /^image\//i.test(String(item.mime_type || '')) || /\.(png|jpe?g|gif|webp|bmp|avif|svg|ico)$/i.test(String(item.name || '')),
          description: "会话材料 · 点击读取",
          content: "",
        });
      message.resources ??= [];
      if (!message.resources.includes(handle)) message.resources.push(handle);
    }
  }
  function append(events: ViewEvent[]) {
  for (const event of events) {
    const d = event.data;
    if (event.type === 'run_start') {
      endedRuns.delete(event.run_id);
      if (!runStarts.has(event.run_id) && typeof event.at === 'number' && event.at > 0) runStarts.set(event.run_id, event.at);
      runEnds.delete(event.run_id);
      stampRunTimes(event.run_id);
      turnState(event.run_id, 'running');
    } else if (event.type === 'run_end') {
      closeRequest(event.run_id);
      endedRuns.add(event.run_id);
      if (typeof event.at === 'number' && event.at > 0) runEnds.set(event.run_id, event.at);
      stampRunTimes(event.run_id);
      // Recovery handoff is not a successful completion; /state remains authoritative.
      turnState(event.run_id, d.model_status === 'recovery_staged' ? 'paused' : runStatus(d.model_status ?? d.status));
    } else if (event.type === "input") {
      const message: MessageView = {
        id: `event:${event.sequence}`,
        role: "user",
        speaker: d.speaker || "我",
        time: time(event.at),
        text: d.text || "",
        sequence: event.sequence,
        textTotal: event.content_length,
        runId: event.run_id,
        inputKind: d.input_kind || (String(d.message_id || '').startsWith('question_answer:') ? 'question_answer' : undefined),
        questionId: d.question_id || String(d.text || '').match(/^人类对已登记问题的回答（[^\n]*\n问题ID：([^\n]+)/)?.[1],
        questionPrompt: d.question_prompt,
        requestedSkills: (() => {
          const names = normalizeSkillNames(d.requested_skills);
          return names.length ? names : undefined;
        })(),
        requestedMemories: (() => {
          const items = normalizeRequestedMemories(d.requested_memories);
          return items.length ? items : undefined;
        })(),
        branchable: true,
        forkAfterId: d.fork_after_available === true ? `event:${event.sequence}` : undefined,
      };
      // Admission can record the original input after a fast run's output.
      // Only its verified initial input belongs before that output; a host-started
      // run's first human follow-up still keeps its actual arrival position.
      const first = firstMessages.get(event.run_id);
      if (d.initial_input === true && first) messages.splice(messages.indexOf(first), 0, message);
      else messages.push(message);
      if (!firstMessages.has(event.run_id)) firstMessages.set(event.run_id, message);
      artifacts(message, d.artifacts);
    } else if (event.type === "model_start") {
      endedRuns.delete(event.run_id);
      turnState(event.run_id, 'running');
      const message = modelStage(event);
      message.model = d.model;
      if (Number.isFinite(event.at) && event.at > 0) message.startedAt = event.at;
    } else if (event.type === "model_delta") {
      if (!['reasoning', 'text'].includes(d.kind) || typeof d.text !== 'string' || !d.text) continue;
      const message = modelStage(event);
      const active = openRequests.get(event.run_id) === message && !endedRuns.has(event.run_id);
      if (d.kind === "reasoning") {
        message.reasoning += String(d.text || "");
        if (active && !message.streamed) message.phase = "thinking";
      } else if (d.kind === "text") {
        message.text += String(d.text || "");
        message.streamed = true;
        if (active) message.phase = "streaming";
      }
    } else if (event.type === "model_end") {
      const message = modelStage(event);
      if (openRequests.get(event.run_id) === message) openRequests.delete(event.run_id);
      message.phase = d.status === "cancelled" ? "stopped" : ["failed","truncated"].includes(d.status) ? "failed" : "completed";
      if (message.phase === 'failed' && ['read_timeout', 'stream_interrupted'].includes(d.failure_kind)) message.failureKind = d.failure_kind;
      message.usage = d.usage;
      message.timing = d as MessageView["timing"];
    } else if (event.type === "speech_segment") {
      if (stages.get(event.run_id)?.streamed) continue;
      // A tool stage has ended; subsequent speech belongs to the next model
      // response, which the final event will replace in place.
      if (stages.get(event.run_id)?.tools?.length) stages.delete(event.run_id);
      const message = stage(event);
      message.text += String(d.text || "") + "\n";
      message.sequence = event.sequence;
    } else if (event.type === "assistant_stage_decision" && d.has_tool_call) {
      stages.delete(event.run_id);
    } else if (event.type === "tool_start" || event.type === "tool_result") {
      const key = `${event.run_id}:${d.call_ref}`;
      let tool = tools.get(key);
      if (!tool) {
        tool = {
          id: key,
          name: d.tool_type,
          target: "",
          status: "running",
          input: {},
          output: "",
        };
        tools.set(key, tool);
        const message = stage(event);
        message.tools ??= [];
        message.tools.push(tool);
      }
      if (event.type === "tool_start") {
        tool.inputSequence = event.sequence;
        tool.startedAt = event.at;
        tool.target = toolTarget(String(d.summary || ""));
      }
      else {
        tool.resultSequence = event.sequence;
        const callStatus = runStatus(d.status);
        tool.status = callStatus === 'completed' ? runStatus(d.execution?.status || d.status) : callStatus;
        tool.duration =
          typeof d.duration_ms === "number"
            ? `${(d.duration_ms / 1000).toFixed(2)} s`
            : undefined;
        tool.timing = d.timing;
        tool.exitCode =
          typeof d.execution?.exit_code === "number"
            ? d.execution.exit_code
            : undefined;
        tool.outputTotal = event.content_length;
        tool.process =
          !!d.execution?.run_id &&
          ["run_command", "read_task_output", "exec_run", "exec_status"].includes(d.tool_type);
        if (isUnchangedReceipt(tool.name, d)) tool.status = 'unchanged';
        else if (tool.process && tool.status === 'failed' && d.execution.status === 'failed' &&
          tool.exitCode !== undefined && tool.exitCode !== 0 && (!d.reason || d.reason === d.execution.reason || d.reason === 'failed'))
          tool.status = 'process_exit';
        if (tool.status === 'failed') tool.failureReason = d.reason || d.execution?.reason;
        artifacts(stage(event), d.artifacts);
      }
    } else if (event.type === "file_change") {
      messages.push({id:`edit:${event.sequence}`, role:"assistant", speaker:session.speaker,
        time:time(event.at), runId:event.run_id, text:String(d.text || ""),
        sequence:event.sequence, textTotal:event.content_length,
        edit:{path:d.path, operation:d.operation, previewUnavailable:d.preview_unavailable, truncated:!!d.truncated,
          addedLines:d.added_lines, removedLines:d.removed_lines}});
      messages.at(-1)!.turnStatus = turnStates.get(event.run_id);
    } else if (event.type === "final") {
      let message = stages.get(event.run_id);
      closeRequest(event.run_id);
      // A failed request's partial output and diagnosis are not the turn's final delivery.
      if (!message || message.tools?.length || message.phase === 'failed' || message.phase === 'stopped' ||
          (message.requestId && !d.text && (message.text || message.reasoning))) {
        stages.delete(event.run_id);
        message = stage(event);
      }
      message.text = String(d.text || "");
      message.isFinal = true;
      message.forkAfterId = d.fork_after_available === true ? `event:${event.sequence}` : undefined;
      // Backend final.status is the explicit turn-frame outcome (not model_end),
      // needed for role history without run_end. Its mere presence/text is not
      // completion, and it cannot override a stronger run_end or current /state.
      const finalOutcome = runStatus(d.status);
      if (!endedRuns.has(event.run_id) && ['completed', 'failed', 'stopped'].includes(finalOutcome)) {
        if (typeof event.at === 'number' && event.at > 0 && !runEnds.has(event.run_id)) {
          runEnds.set(event.run_id, event.at);
          stampRunTimes(event.run_id);
        }
        turnState(event.run_id, finalOutcome);
      }
      message.sequence = event.sequence;
      message.textTotal = event.content_length;
      if (message.phase) message.phase = d.status === "stopped" ? "stopped" : d.status === "failed" ? "failed" : "completed";
      artifacts(message, d.artifacts);
      stages.delete(event.run_id);
      if (!message.text && !message.resources?.length) {
        message.role = "event";
        message.text = d.status === "stopped" ? "运行已停止" : d.status === "failed" ? "本轮执行失败" : "本轮静默结束";
      }
    } else if (event.type === "file_ready") {
      artifacts(stage(event), [d]);
    } else if (
      ["run_error", "stream_error", "turn_stopped"].includes(event.type)
    ) {
      messages.push({
        id: `event:${event.sequence}`,
        role: "event",
        speaker: session.speaker,
        time: time(event.at),
        text: String(d.reason || d.message || "运行已停止"),
        runId: event.run_id,
      });
    }
  }
  return { messages, resources };
  }
  return {append};
}
function time(at: number) {
  return new Date(at * 1000).toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Older tool_start records used a sanitized JSON argument object as summary. */
function toolTarget(summary: string): string {
  if (!summary.startsWith("{")) return summary;
  try {
    const args = JSON.parse(summary);
    for (const key of ["description", "title", "command", "path", "file_path", "query", "url"])
      if (typeof args[key] === "string" && args[key])
        return args[key].replace(/\s+/g, " ").slice(0, 160);
    return "";
  } catch {
    // Historical list previews could truncate JSON. Full arguments stay readable on expansion.
    return "";
  }
}
