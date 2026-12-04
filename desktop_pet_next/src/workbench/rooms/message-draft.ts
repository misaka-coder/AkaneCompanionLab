import { makeRequestId, type RoomPostBody, type RoomWakePolicy } from "./types";

export function newRoomDraft() {
  return {
    text: "", policy: "all" as RoomWakePolicy, mentions: [] as string[], replyTo: null as number | null,
    posting: false, error: "", retry: null as { signature: string; requestId: string } | null,
  };
}

// A request identity belongs to one room draft and its effective send intent.
// Never turn unknown/stale @ IDs into a broadcast; the server validates membership.
export function prepareRoomPost(draft: ReturnType<typeof newRoomDraft>): RoomPostBody {
  const mentions = [...new Set(draft.mentions)];
  const payload = {
    body: draft.text.trim(), ...(mentions.length ? { mentions } : { wake_policy: draft.policy }),
    ...(draft.replyTo === null ? {} : { reply_to_seq: draft.replyTo }),
  };
  const signature = JSON.stringify(payload);
  if (draft.retry?.signature !== signature) draft.retry = { signature, requestId: makeRequestId("msg") };
  return { ...payload, request_id: draft.retry.requestId };
}
