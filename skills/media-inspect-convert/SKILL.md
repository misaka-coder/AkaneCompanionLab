---
name: media-inspect-convert
description: Use when run_command is available and the user needs to inspect audio/video metadata or convert, trim, resample, change speed, normalize volume, or re-encode an existing media resource.
metadata:
  required_tools:
    - run_command
---

# Media Inspect & Convert

Directly operate existing audio/video resources with `ffprobe` and `ffmpeg` through `run_command`.
Use this workflow when `run_command` is available in the capability catalog, including on-demand exposure.

## When to load

- The user asks for the real specs of an existing media file: duration, codec, sample rate, channels, bitrate, resolution, fps, whether it has an audio track.
- The user asks to convert, trim a segment, resample/change channels, change speed, adjust or normalize volume, fade in/out, or remove leading/trailing silence of an existing media resource.
- A media handle (`file_*`, `img_*`, `audio_*`, `gen_*`) already exists in this session's context and the user wants the resulting file delivered or kept in the workspace.

## When NOT to load

- `run_command` is unavailable. Use an available media capability if it fits the request; otherwise report the limitation.
- An installed media capability already covers the request. Use that capability's schema instead of loading a second conversion recipe.
- The task is transcription, vocal separation, voice cleaning, dataset slicing, or voice-clone covers. Use their currently available tools; do not assume an optional capability is installed.
- A simple chat question with no actual media resource to operate on. Do not invent a command to "check" something that does not exist.

## Handle and resource rules

- Always reuse the **exact handle** already shown in context. Never invent handles and never pass `latest` to `run_command`.
- Do not try to decrypt DRM-protected media or proprietary platform cache formats such as `ncm`, `qmc`,
  `kgm`, or `mgg`. Ask for a normal user-owned source such as WAV, MP3, FLAC, M4A, or MP4 instead.
- Stage the input with `input_resources` using `as` = a safe relative path such as
  `inputs/source.wav`. This creates a fresh directory for that run: omit `cwd` and
  use the staged relative input path. Restage handles for each later command.
- Declare outputs with `output_globs` relative to that directory, e.g. `result.mp3`.
  The examples write to its root, so no extra output directory is needed. If you
  choose a subdirectory, create it using the host's actual Shell first.
- Existing project files can instead be processed in their authorized `cwd`, without
  `input_resources`; `output_globs` then registers matching new or changed files there.
- For routine conversion commands, prefer `ffmpeg -hide_banner -loglevel error -y ...` so a successful run
  does not fill the tool result with progress noise; failures still return the relevant error.

## Inspect with ffprobe

One call, then read the JSON yourself:

```
ffprobe -v error -show_format -show_streams -print_format json inputs/source.mp4
```

Parse duration, bit_rate, and per-stream codec/sample_rate/channels/width/height/fps from the result and answer naturally.

## Convert with ffmpeg

Format conversion:

```
ffmpeg -y -i inputs/source.wav -codec:a libmp3lame -q:a 2 result.mp3
```

Fast video trim (`-ss` before `-i` for input seeking; stream copy may start on a nearby keyframe):

```
ffmpeg -y -ss 00:00:05 -i inputs/source.mp4 -t 10 -c copy clip.mp4
```

When the boundary must be accurate, re-encode instead of using stream copy, for example:

```
ffmpeg -y -ss 00:00:05 -i inputs/source.mp4 -t 10 -c:v libx264 -c:a aac clip.mp4
```

For an audio-only trim, also re-encode with an explicit audio codec instead of `-c copy`.

Resample / channels:

```
ffmpeg -y -i inputs/source.wav -ar 44100 -ac 2 -codec:a pcm_s16le result.wav
```

Change speed (audio only):

```
ffmpeg -y -i inputs/source.wav -filter:a atempo=1.5 faster.wav
```

One `atempo` stage should stay between 0.5 and 2.0 for broad ffmpeg compatibility. Chain stages for
larger changes, such as `atempo=2.0,atempo=2.0` for 4x or `atempo=0.5,atempo=0.5` for 0.25x.

Adjust / normalize volume:

```
ffmpeg -y -i inputs/source.wav -filter:a volume=6dB louder.wav
ffmpeg -y -i inputs/source.wav -filter:a loudnorm normalized.wav
```

Fade in / out:

```
ffmpeg -y -i inputs/source.wav -af "afade=t=in:st=0:d=1,afade=t=out:st=2:d=1" faded.wav
```

The example assumes a 3-second output. For a real fade-out, inspect the effective output duration first
and set the fade-out start to `duration - fade_duration`; do not blindly reuse `st=2`.

Remove leading and trailing silence while preserving pauses in the middle:

```
ffmpeg -y -i inputs/source.wav -af "silenceremove=start_periods=1:start_duration=0.12:start_threshold=-50dB:start_silence=0.02:detection=peak,areverse,silenceremove=start_periods=1:start_duration=0.12:start_threshold=-50dB:start_silence=0.02:detection=peak,areverse" trimmed.wav
```

Do not replace this with `stop_periods=1`: that can stop at the first silence inside speech or music and
discard everything after it. For videos known to contain both streams, apply audio filters with
`-filter:a` and map the intended video/audio streams; changing video speed requires `setpts` on the video
stream together with `atempo` on the audio.

## Platform differences

- Check `ffprobe`/`ffmpeg` availability on the actual executor; the examples assume they are on `PATH`.
- For staged resources, use the exact relative `as` paths. For existing project files,
  use paths relative to the actual project directory. Follow the host's Shell syntax.
- Long-running operations return `running` with `task_ref`. Continue independent work;
  completions return at a later request boundary. Query with `read_task_output` when
  the result is needed, rather than rerunning the conversion.

## Reading results

- Read returned output first. Use `read_task_output` for a running task or omitted evidence needed for verification.
- A conversion is only a success when `status` is `completed`. Then check `artifact_status` and `generated_resources`: only a `registered` `artifact_status` with real `gen_*` handles means the outputs were recorded.
- If the user wants an ordinary file, call `send_file` once with the exact `gen_*` handle from
  `generated_resources`.
- For an audio output in QQ, call `send_audio` with that same handle to send a playable voice bubble.
  Use `send_file` separately when the user asks for the ordinary file; if both are requested, the two
  delivery calls may be made together. Non-audio handles are not accepted by `send_audio`.
- Treat the delivery tool result as authoritative. Do not loop delivery calls or report delivery
  based only on the command's `exit_code`.

## Failure handling

- `failed` / `timed_out` / `cancelled`: report the actual failure and inspect any returned
  artifacts; a failed command does not prove that no files were written.
- `registration_failed` or empty `generated_resources`: inspect the actual files and
  registration feedback, then register usable output with an available file tool or
  correct the command. Repeat the conversion only when necessary.
- A missing `ffmpeg`/`ffprobe` returns a clear failure status; report the dependency as unavailable instead of fabricating a result.
