/**
 * Frame-paced text reveal for streaming messages.
 *
 * The event feed arrives in bursts: the provider coalesces deltas for about
 * 100ms and the viewer polls for them, so one poll can deliver a whole
 * paragraph. Painting each burst as-is makes the text jump several times a
 * second. This reveals every burst across the time until the next one, so the
 * eye sees continuous motion at the frame rate instead of polling rate.
 *
 * Display pacing only: `text`/`reasoning` stay the authority for copying,
 * totals and the projection; the reveal never shortens them, and a message
 * without a live phase is never delayed.
 */
export interface PacedMessage {
  id: string;
  text: string;
  reasoning?: string;
  streamText?: string;
  streamReasoning?: string;
}

/** A burst larger than this is fast-forwarded instead of replayed in full. */
const BURST = 1200;
/** Characters kept for the tail when fast-forwarding an oversized burst. */
const TAIL = 120;
/** Longest single frame we integrate, so a stalled frame cannot dump a burst. */
const MAX_FRAME = 0.12;

export interface Typing {
  /** Register the newest projection object for a message and reveal its growth. */
  follow(message: PacedMessage, live: boolean): void;
  /** Forget every reveal, e.g. when the viewed session changes. */
  reset(): void;
  /** Advance by seconds; returns whether anything is still revealing. */
  step(seconds: number): boolean;
}

interface Channel {
  message: PacedMessage;
  source: "text" | "reasoning";
  target: "streamText" | "streamReasoning";
  shown: number;
  live: boolean;
}

const SOURCES = ["text", "reasoning"] as const;
const target = (source: "text" | "reasoning") =>
  source === "text" ? "streamText" : "streamReasoning";

function motion() {
  try {
    return !(
      typeof matchMedia === "function" &&
      matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  } catch {
    return true;
  }
}

/** Never cut a surrogate pair in half; a lone half would render as a box. */
function whole(text: string, cut: number) {
  if (cut <= 0) return 0;
  if (cut >= text.length) return text.length;
  const code = text.charCodeAt(cut - 1);
  return code >= 0xd800 && code <= 0xdbff ? cut + 1 : cut;
}

export function createTyping(
  {
    drain = 0.24,
    minRate = 140,
    maxRate = 2400,
    animate = motion(),
    schedule = (run: () => void) =>
      typeof requestAnimationFrame === "function"
        ? requestAnimationFrame(run)
        : setTimeout(run, 16),
    clock = () => performance.now(),
  }: {
    /** Seconds a full burst should take to reveal. */
    drain?: number;
    minRate?: number;
    maxRate?: number;
    animate?: boolean;
    schedule?: (run: () => void) => unknown;
    clock?: () => number;
  } = {},
): Typing {
  const channels = new Map<string, Channel>();
  let running = false;
  let epoch = 0;

  function paint(channel: Channel) {
    const text = channel.message[channel.source] ?? "";
    channel.shown = Math.min(channel.shown, text.length);
    // An empty first frame is intentional: showing the full burst here would
    // flash a paragraph before rewinding to its first characters.
    channel.message[channel.target] =
      channel.shown >= text.length
        ? undefined
        : text.slice(0, channel.shown);
  }

  function step(seconds: number) {
    let revealing = false;
    for (const [key, channel] of channels) {
      const text = channel.message[channel.source] ?? "";
      let backlog = text.length - channel.shown;
      if (backlog < 0) {
        channel.shown = text.length;
        backlog = 0;
      }
      if (backlog > BURST) {
        channel.shown = text.length - TAIL;
        backlog = TAIL;
      }
      if (backlog > 0) {
        const rate = Math.min(maxRate, Math.max(minRate, backlog / drain));
        const advance = Math.max(1, Math.round(rate * seconds));
        channel.shown = whole(text, Math.min(text.length, channel.shown + advance));
      }
      paint(channel);
      if (channel.shown < text.length) revealing = true;
      else if (!channel.live) channels.delete(key);
    }
    return revealing;
  }

  function pump() {
    running = true;
    const current = epoch;
    let previous = clock();
    const frame = () => {
      if (current !== epoch) return;
      const now = clock();
      const seconds = Math.min(MAX_FRAME, Math.max(0.008, (now - previous) / 1000));
      previous = now;
      if (step(seconds)) schedule(frame);
      else running = false;
    };
    schedule(frame);
  }

  function follow(message: PacedMessage, live: boolean) {
    for (const source of SOURCES) {
      const name = target(source);
      const key = `${message.id}\u0000${source}`;
      const channel = channels.get(key);
      if (!channel) {
        if (!live || !animate) {
          if (message[name] !== undefined) message[name] = undefined;
          continue;
        }
        // Reveal from the first character so the opening burst also types out;
        // BURST keeps a session opened mid-run from replaying its history.
        channels.set(key, { message, source, target: name, shown: 0, live });
        paint(channels.get(key)!);
        continue;
      }
      // The projection builds new objects every poll; re-point the reveal and
      // re-apply the slice the fresh object lost.
      channel.message = message;
      channel.live = live;
      paint(channel);
    }
    if (animate && !running) pump();
  }

  return {
    follow,
    reset() {
      epoch++;
      channels.clear();
      running = false;
    },
    step,
  };
}
