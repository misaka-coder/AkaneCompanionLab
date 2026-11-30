import { describe, expect, it } from "vitest";
import { createEventProjection, projectEvents, runStatus } from "./projection";
import type { ViewEvent } from "../transport/api";
import type { SessionView } from "./models";

const session: SessionView = { id: "a", name: "伙伴", speaker: "伙伴", kind: "agent", status: "idle", archived: false, model: "test" };
const event = (sequence: number, type: string, data = {}, run_id = "one"): ViewEvent =>
  ({ sequence, type, data, run_id, at: 1, content_length: 0 });

describe("durable workbench projection", () => {
  it('keeps observed run boundaries separate from individual requests, including partial history', () => {
    const fold = createEventProjection(session);
    const result = fold.append([
      {...event(1, 'run_start'), at: 1000},
      {...event(2, 'model_start', {request_id: 'clock'}), at: 1005},
    ]);
    expect(result.messages[0]).toMatchObject({runStartedAt: 1000, startedAt: 1005});
    expect(result.messages[0].runEndedAt).toBeUndefined();
    fold.append([{...event(3, 'run_end', {status: 'completed'}), at: 1025}]);
    expect(result.messages[0].runEndedAt).toBe(1025);
    fold.append([{...event(4, 'final', {text: 'late delivery', status: 'completed'}), at: 1030}]);
    expect(result.messages[0].runEndedAt).toBe(1025);
    const partial = projectEvents([
      {...event(2, 'model_start', {request_id: 'clock'}), at: 1005},
      {...event(3, 'run_end', {status: 'completed'}), at: 1025},
    ], session);
    expect(partial.messages[0].runStartedAt).toBeUndefined();
    expect(partial.messages[0].runEndedAt).toBe(1025);
    fold.append([
      {...event(5, 'run_start'), at: 1100},
      {...event(6, 'model_start', {request_id: 'retry-clock'}), at: 1101},
      {...event(7, 'run_end', {status: 'completed'}), at: 1125},
    ]);
    expect(result.messages.every(m => m.runStartedAt === 1000 && m.runEndedAt === 1125)).toBe(true);
  });
  it('marks only explicit finals and keeps the turn outcome separate from a request or recovered job', () => {
    const fold = createEventProjection(session);
    const first = fold.append([event(1,'run_start'),event(2,'model_start',{request_id:'m'}),event(3,'model_end',{request_id:'m',status:'completed'})]);
    expect(first.messages[0]).toMatchObject({phase:'completed',turnStatus:'running'}); expect(first.messages[0].isFinal).toBeUndefined();
    fold.append([event(4,'final',{text:'delivered',status:'completed'})]);
    expect(first.messages[0]).toMatchObject({isFinal:true,turnStatus:'completed'});
    fold.append([event(5,'run_start'),event(6,'model_start',{request_id:'retry'}),event(7,'run_end',{model_status:'recovery_staged'})]);
    expect(first.messages.every(m=>m.turnStatus==='paused')).toBe(true);
    expect(first.messages[1].isFinal).toBeUndefined();
  });
  it('does not invent successful final status for legacy records and keeps later resources after final', () => {
    const result=projectEvents([event(1,'final',{text:'legacy'}),event(2,'file_ready',{handle:'file1',name:'late.txt'})],session);
    expect(result.messages[0].isFinal).toBe(true); expect(result.messages[0].turnStatus).toBeUndefined();
    expect(result.messages[1].resources).toEqual(['file1']); expect(result.messages[1].isFinal).toBeUndefined();
  });
  it("preserves a paused job's actual status", () => {
    expect(runStatus("paused")).toBe("paused");
  });
  it('uses real run_end including branch status and never lets a final reset completion', () => {
    const fold=createEventProjection(session);
    fold.append([event(1,'model_start',{request_id:'m'}),event(2,'run_end',{model_status:'completed'})]);
    const result=fold.append([event(3,'final',{text:'late delivery'})]);
    expect(result.messages[0]).toMatchObject({isFinal:true,turnStatus:'completed'});
    fold.append([event(4,'run_end',{status:'stopped'})]);
    expect(result.messages[0].turnStatus).toBe('stopped');
    fold.append([event(5,'final',{text:'late final with weaker outcome',status:'completed'})]);
    expect(result.messages[0].turnStatus).toBe('stopped');
    fold.append([event(6,'run_start')]);
    expect(result.messages[0].turnStatus).toBe('running');
  });
  it('requires explicit backend final outcome, never final presence or request completion', () => {
    for (const status of [undefined,'unrecognized']) {
      const result=projectEvents([event(1,'run_start'),event(2,'model_start',{request_id:'m'}),
        event(3,'model_end',{request_id:'m',status:'completed'}),event(4,'final',{text:'delivered',status})],session);
      expect(result.messages[0]).toMatchObject({isFinal:true,turnStatus:'running'});
    }
    for (const status of ['completed','failed','stopped']) {
      const result=projectEvents([event(1,'run_start'),event(2,'final',{text:'role final',status})],session);
      expect(result.messages[0]).toMatchObject({isFinal:true,turnStatus:status});
    }
  });
  it('folds appended events with the same result as a fresh projection, including late input and tool pairs', () => {
    const events = [event(1,'model_start',{request_id:'m'}),event(2,'input',{text:'问题'}),
      event(3,'model_delta',{request_id:'m',kind:'text',text:'检查。'}),
      event(4,'tool_start',{call_ref:'t',tool_type:'run_command'}),
      event(5,'tool_result',{call_ref:'t',tool_type:'run_command',status:'succeeded'}),
      event(6,'final',{text:'完成。'})];
    const fold = createEventProjection(session);
    fold.append(events.slice(0,3));
    expect(fold.append(events.slice(3))).toEqual(projectEvents(events,session));
    expect(fold.append([])).toEqual(projectEvents(events,session));
  });
  it("replaces the streamed final stage without repeating speech after tools", () => {
    const events = [event(1, "speech_segment", {text: "先检查。"}),
      event(2, "assistant_stage_decision", {has_tool_call: true}),
      event(3, "tool_start", {call_ref:"t", tool_type:"run_command"}),
      event(4, "tool_result", {call_ref:"t", tool_type:"run_command", status:"succeeded"}),
      event(5, "speech_segment", {text:"完成。"}), event(6, "final", {text:"完成。"})];
    const result = projectEvents(events, session);
    expect(result.messages.map(m => m.text)).toEqual(["先检查。\n", "", "完成。"]);
    expect(result.messages.flatMap(m => m.tools ?? [])).toHaveLength(1);
    expect(projectEvents(events, session)).toEqual(result);
  });
  it("keeps identical legitimate sentences and interleaved run identities", () => {
    const result = projectEvents([event(1,"speech_segment",{text:"继续。"}),
      event(2,"speech_segment",{text:"另一个运行。"},"two"),
      event(3,"speech_segment",{text:"继续。"}), event(4,"final",{text:"继续。\n继续。"})], session);
    expect(result.messages.map(m => m.text)).toEqual(["继续。\n继续。", "另一个运行。\n"]);
  });
  it("shows actual failures and silent completion without invented success", () => {
    const result = projectEvents([event(1,"tool_result",{call_ref:"t",tool_type:"run_command",status:"failed",execution:{exit_code:3}}),
      event(2,"final",{text:""})],session);
    expect(result.messages[0].tools?.[0]).toMatchObject({status:"failed",exitCode:3});
    expect(result.messages[1]).toMatchObject({role:"event",text:"本轮静默结束"});
    expect(projectEvents([event(1,"final",{status:"failed",text:""})],session).messages[0].text).toBe("本轮执行失败");
  });
  it("places a fast run's first input before its output without moving later interjections", () => {
    const result=projectEvents([event(1,"speech_segment",{text:"已处理。"}),
      event(2,"input",{text:"检查",initial_input:true}),event(3,"input",{text:"再查一下",initial_input:false})],session);
    expect(result.messages.map(m=>m.text)).toEqual(["检查","已处理。\n","再查一下"]);
  });
  it("keeps the first human follow-up after a background run's failed requests", () => {
    const previous = [event(1,"model_start",{request_id:"background"}),
      event(2,"model_end",{request_id:"background",status:"failed",elapsed_ms:36726.9})];
    const input = event(3,"input",{text:"在吗伙伴，继续吧",initial_input:false});
    const fold = createEventProjection(session);
    fold.append(previous);
    const result = fold.append([input]);
    expect(result.messages.map(message => message.id)).toEqual(["model:background","event:3"]);
    expect(projectEvents([...previous,input],session)).toEqual(result);
    expect(projectEvents([...previous,event(4,"input",{text:"旧记录缺少初始身份"})],session)
      .messages.at(-1)?.id).toBe("event:4");
  });
  it("shows genuine reasoning and partial text before completion without duplicating sentences",()=>{
    const result=projectEvents([event(1,"model_start",{request_id:"m",model:"actual"}),
      event(2,"model_delta",{request_id:"m",kind:"reasoning",text:"实际返回思考"}),
      event(3,"model_delta",{request_id:"m",kind:"text",text:"正在写"})],session);
    expect(result.messages).toHaveLength(1);
    expect(result.messages[0]).toMatchObject({phase:"streaming",reasoning:"实际返回思考",text:"正在写",runId:"one"});
    const done=projectEvents([event(1,"model_start",{request_id:"m"}),event(2,"model_delta",{request_id:"m",kind:"text",text:"完成。"}),
      event(3,"model_end",{request_id:"m",status:"completed",elapsed_ms:1000}),event(4,"speech_segment",{text:"完成。"}),event(5,"final",{text:"完成。"})],session);
    expect(done.messages).toHaveLength(1);expect(done.messages[0].text).toBe("完成。");
  });
  it('only a timestamped nonempty public delta advances the request output clock', () => {
    const fold = createEventProjection(session);
    const delta = (n:number, kind:string, text:string, at:number) => ({...event(n, 'model_delta', {request_id:'m', kind, text}), at});
    const [request] = fold.append([event(1,'model_start',{request_id:'m'})]).messages;
    expect(request.lastVisibleDeltaAt).toBeUndefined();
    fold.append([delta(2,'reasoning','片段',11), delta(3,'text','',12), delta(4,'tool_arguments','{}',13)]);
    expect(request).toMatchObject({phase:'thinking', lastVisibleDeltaAt:11, reasoning:'片段', text:''});
    fold.append([delta(5,'text','部分正文',21)]);
    expect(request).toMatchObject({phase:'streaming', lastVisibleDeltaAt:21});
    fold.append([delta(6,'text','旧记录没有时间',0)]);
    expect(request.lastVisibleDeltaAt).toBeUndefined();
    const next = fold.append([event(7,'model_start',{request_id:'retry'})]).messages[1];
    expect(request.phase).toBe('inactive'); expect(next.lastVisibleDeltaAt).toBeUndefined();
    fold.append([event(8,'run_end',{status:'failed'})]);
    expect(next.phase).toBe('inactive');
    fold.append([delta(9,'reasoning','迟到数据',30)]);
    expect(request.phase).toBe('inactive');
  });
  it.each(['read_timeout', 'stream_interrupted', 'unknown', undefined])('preserves failed request output and typed reason %s across empty final', kind => {
    const partial = '长片段'.repeat(2000) + '结尾';
    const result = projectEvents([event(1,'model_delta',{request_id:'m',kind:'reasoning',text:partial}),
      event(2,'model_delta',{request_id:'m',kind:'text',text:'已收到'}),
      event(3,'model_end',{request_id:'m',status:'truncated',failure_kind:kind,elapsed_ms:39000}),
      event(4,'final',{status:'failed',text:''})], session);
    expect(result.messages).toHaveLength(2);
    expect(result.messages[0]).toMatchObject({role:'assistant',phase:'failed',reasoning:partial,text:'已收到',timing:{elapsed_ms:39000}});
    expect(result.messages[0].startedAt).toBeUndefined();
    expect(result.messages[0].failureKind).toBe(kind === 'unknown' ? undefined : kind);
    expect(result.messages[1]).toMatchObject({role:'event',text:'本轮执行失败'});
  });
  it("keeps readable command targets across process receipts and historical JSON summaries", () => {
    const result = projectEvents([
      event(1, "tool_start", {call_ref:"t", tool_type:"run_command", summary:'{"command":"git status --short","cwd":"F:/project"}'}),
      event(2, "tool_result", {call_ref:"t", tool_type:"run_command", status:"succeeded", execution:{reason:"process_running"}}),
      event(3, "tool_start", {call_ref:"old", tool_type:"run_command", summary:'{"command":"truncated'})
    ], session);
    expect(result.messages[0].tools?.map(t => t.target)).toEqual(["git status --short", ""]);
  });
  it("projects normalized requested_skills metadata on user input events without altering text", () => {
    const result = projectEvents([
      event(1, "input", {
        text: "帮我画一张白圣女",
        requested_skills: [" draw-cecilia ", "draw-cecilia", "", "coding-project"],
      }),
    ], session);
    expect(result.messages[0]).toMatchObject({
      role: "user",
      text: "帮我画一张白圣女",
      requestedSkills: ["draw-cecilia", "coding-project"],
    });
  });
  it("projects normalized requested_memories metadata on user input events without altering text", () => {
    const result = projectEvents([
      event(1, "input", {
        text: "那晚真的好暖",
        requested_memories: [
          { memory_id: " ep-1 ", conversation: "", title: "深夜台灯", period_label: "2026-11-20", node_type: "episodic" },
          { memory_id: "ep-1", conversation: "current", title: "重复忽略" },
        ],
      }),
    ], session);
    expect(result.messages[0]).toMatchObject({
      role: "user",
      text: "那晚真的好暖",
      requestedMemories: [
        { memory_id: "ep-1", conversation: "current", title: "深夜台灯", period_label: "2026-11-20", node_type: "episodic" },
      ],
    });
  });
});
