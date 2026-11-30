---
name: custom-music-card
description: Send a QQ custom music card through onebot_action when the user requests this surface and a public playable audio URL is available.
metadata:
  required_tools:
    - onebot_action
---

# Custom Music Card

Use the OneBot `music` segment with `type=custom` only after the requested
audio and cover have been obtained. The card shell can render even when the
audio is not playable, so the transport receipt is not playback proof.

## Contract

```json
{"type":"music","data":{"type":"custom","url":"<click-through page>","audio":"<public direct audio URL>","title":"...","singer":"...","image":"<public image URL>"}}
```

- `url` is the page opened when the card is clicked.
- `audio` must be a public, client-reachable, direct audio resource. A page,
  HTML response, signed video stream, or login/VIP URL is not sufficient.
- `image` must be a non-empty public HTTP(S) image URL.
- The card may be accepted by OneBot while playback still fails because of
  client reachability, expiry, copyright, or access control.

## Workflow

1. For a native card, use an exact NetEase track with `send_music_card` if that
   tool is available. QQ Music native cards are not supported. A native failure
   does not authorize silently switching the requested delivery surface.
2. For a downloaded source, if `run_command` is available, use the host `yt-dlp`, keep the
   registered audio artifact, and obtain a genuinely public audio URL before
   constructing the card. Do not re-download an artifact in a new temporary
   directory without checking whether it is still available.
3. Obtain a cover URL and send one custom segment with `onebot_action` using
   `send_group_msg` or `send_private_msg` for the authorized target. Treat
   `retcode=0` as queue acceptance only; do not claim
   playback until the client has actually played it.

Reading this manual does not grant `onebot_action`. If you are a child without
that tool and the user asks the parent to send a card, relay the request through
`agent_message` rather than looking for a separate shell sending script.

Do not bypass login, DRM, membership, copyright, or regional restrictions. If
the only available source is blocked, report that boundary and offer a native
card, a public alternative, or an ordinary file instead.
