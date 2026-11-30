import { describe, expect, it } from "vitest";
import { createTyping } from "./typing";
import type { PacedMessage } from "./typing";

/** Drive the reveal by hand so the test never depends on a real frame clock. */
function manual() {
  const scheduled: (() => void)[] = [];
  const typing = createTyping({
    animate: true,
    schedule: (run) => scheduled.push(run),
    clock: () => 0,
  });
  return { typing, scheduled };
}

const paced = (text: string): PacedMessage => ({ id: "m1", text });

describe("streamed text reveal", () => {
  it("discards a queued frame after changing the viewed session", () => {
    const {typing, scheduled}=manual();
    typing.follow(paced('old session'),true);
    const oldFrame=scheduled.shift()!;
    typing.reset();
    const next={id:'next',text:'new session'};
    typing.follow(next,true);
    const before=scheduled.length;
    oldFrame();
    expect(scheduled.length).toBe(before);
    expect((next as PacedMessage).streamText).toBe('');
  });
  it("shows a completed message reopened before its first animation frame", () => {
    const {typing}=manual();
    const message: PacedMessage={id:'short-run',text:'A complete answer'};
    typing.follow(message,true);
    expect(message.streamText).toBe('');
    typing.reset();
    typing.follow(message,false);
    expect(message.streamText).toBeUndefined();
  });
  it("reveals growth over frames instead of dumping the burst", () => {
    const { typing } = manual();
    const target = paced("");
    typing.follow(target, true);
    target.text = "一二三四五六七八九十";
    typing.follow(target, true);
    expect(target.streamText).toBe(''); // The incoming paragraph never flashes before its reveal.
    typing.step(0.02);
    const first = target.streamText!;
    expect(first.length).toBeGreaterThan(0);
    expect(first.length).toBeLessThan(target.text.length);
    expect(target.text.startsWith(first)).toBe(true);
    typing.step(0.02);
    expect(target.streamText!.length).toBeGreaterThan(first.length);
  });

  it("finishes the reveal and then defers to the stored text", () => {
    const { typing } = manual();
    const target = paced("hello world");
    typing.follow(target, true);
    while (typing.step(0.05));
    expect(target.streamText).toBeUndefined();
  });

  it("keeps typing a completed message instead of snapping to the end", () => {
    const { typing } = manual();
    const target = paced("a");
    typing.follow(target, true);
    target.text = "a".repeat(40);
    typing.step(0.02);
    // The run finished, but the reveal has not caught up with the last burst.
    typing.follow(target, false);
    const shown = target.streamText!.length;
    expect(shown).toBeLessThan(40);
    typing.step(0.02);
    expect(target.streamText!.length).toBeGreaterThan(shown);
    while (typing.step(0.05));
    expect(target.streamText).toBeUndefined();
  });

  it("keeps the reveal when a poll rebuilds the message object", () => {
    const { typing } = manual();
    const first = paced("");
    typing.follow(first, true);
    first.text = "一二三四五六七八九十";
    typing.step(0.02);
    const shown = first.streamText!.length;
    // A poll replaces every message object; the next one starts empty.
    const rebuilt: PacedMessage = { id: "m1", text: first.text };
    typing.follow(rebuilt, true);
    expect(rebuilt.streamText).toBe(first.streamText);
    expect(rebuilt.streamText!.length).toBe(shown);
  });

  it("fast-forwards an oversized burst and never replays it from the start", () => {
    const { typing } = manual();
    const target = paced("");
    typing.follow(target, true);
    target.text = "x".repeat(5000);
    typing.step(0.016);
    expect(target.streamText!.length).toBeGreaterThan(4000);
    expect(target.streamText!.length).toBeLessThan(5000);
  });

  it("never delays a message without a live phase", () => {
    const { typing } = manual();
    const target = paced("");
    typing.follow(target, false);
    target.text = "静止内容";
    typing.follow(target, false);
    expect(target.streamText).toBeUndefined();
    expect(typing.step(0.05)).toBe(false);
  });

  it("reveals reasoning on the same clock as the answer", () => {
    const { typing } = manual();
    const target: PacedMessage = { id: "m1", text: "", reasoning: "" };
    typing.follow(target, true);
    target.reasoning = "先看调用点，再确认边界。";
    typing.follow(target, true);
    typing.step(0.03);
    expect(target.streamReasoning!.length).toBeGreaterThan(0);
    expect(target.streamReasoning!.length).toBeLessThan(target.reasoning.length);
  });

  it("stops revealing when reduced motion is requested", () => {
    const typing = createTyping({ animate: false, schedule: () => {} });
    const target = paced("");
    typing.follow(target, true);
    target.text = "全部一次给出";
    typing.follow(target, true);
    expect(target.streamText).toBeUndefined();
    expect(typing.step(0.05)).toBe(false);
  });
});
