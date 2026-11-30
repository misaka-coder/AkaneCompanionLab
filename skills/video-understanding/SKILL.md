---
name: video-understanding
description: Use when the user asks what a video actually shows or says — what happened in it, what people or objects appear, what happens at a specific time, actions, scene changes, subtitles, spoken content, or a summary/timeline of the video — and a video attachment is available in the current session.
metadata:
  required_tools:
    - run_command
    - load_images
---

# Video Understanding

Answer questions about the real visual and audio content of a video: frames must be extracted with `ffmpeg` through `run_command`, registered, then loaded through `load_images` into the multimodal round; audio evidence uses an actually installed transcription capability from the current tool list. Never answer from the filename, file size, or metadata alone, and never invent content you could not actually see or hear.

## Scope

Use sampled frames and, when relevant, a transcript to answer content questions.
Metadata/conversion tasks use `media-inspect-convert`; delivery alone needs no analysis.
Reuse the exact indexed video handle (usually `file_*`, including QQ videos). If the
handle is missing from view, inspect the workbench before concluding no video exists.
This workflow needs `run_command` and `load_images` in the available capability
catalog; on-demand tools remain usable. Report genuinely unavailable evidence.

## Workflow

Each `run_command` using `input_resources` stages handles in a fresh directory. Restage
the exact video handle and `as: inputs/source.mp4` for every later command that reads
it; likewise restage a prior `gen_*` handle when needed. When working directly with
existing project files instead, use their actual `cwd` and paths without staging.
`output_globs` alone uses the selected project, or a fresh directory if none is selected.

### 1. Probe the media first

One `run_command` call, then read the JSON yourself:

```
ffprobe -v error -show_format -show_streams -print_format json inputs/source.mp4
```

Stage the video with `input_resources` and omit `cwd`. Read duration, resolution, fps, codecs and stream presence. If probing fails, preserve the actual reason.

### 2. Choose the viewing strategy yourself

Choose from the question and probed duration:

- Short video: a few evenly spaced frames (e.g. every few seconds).
- Medium video: an overview pass first, then reframe around the interesting time segment.
- Long video: a low-density overview only; never extract hundreds of frames in one pass.
- Specific-time question: extract around that moment (before and after it), not the whole video.
- Obvious scene changes: `select='gt(scene,0.3)'` frame selection can be used instead of plain sampling.
- Static image or slideshow: lower the density; a few frames are enough.
- Speech/subtitle/lyrics question: prefer a transcript (step 6); frames alone are insufficient evidence.

### 3. Make one or more contact sheets for the overview

```
ffmpeg -hide_banner -loglevel error -y -i inputs/source.mp4 -vf "fps=36/DURATION,scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2,drawtext=text='%{pts\\:hms}':x=8:y=h-th-8:fontsize=18:fontcolor=white:box=1:boxcolor=black@0.65,tile=4x3:nb_frames=12:padding=4:margin=4" -frames:v 3 overview_%02d.jpg
```

- For a broad "what happens" question, prefer contact sheets before loading many individual frames. Use one 3x3 sheet (9 frames) for a short or quiet video; use two to five 3x3/4x3 sheets for a longer, faster, or scene-dense video. Read sheets by filename and cells left-to-right, top-to-bottom.
- Choose `SHEET_COUNT` from 1 to 5 and `CELLS_PER_SHEET` as 9 or 12. Replace `36` in the example with `SHEET_COUNT * CELLS_PER_SHEET`, replace `DURATION` with the probed duration, and set `-frames:v SHEET_COUNT`. This samples the entire video in temporal order and emits sequential files such as `overview_01.jpg`, `overview_02.jpg`, and `overview_03.jpg`.
- Keep every completed sheet roughly 1200-1600 pixels wide. Prefer several legible sheets over one sheet with dozens of tiny cells; do not exceed five sheets in one overview because `load_images` accepts at most five images per call.
- Burn a timestamp into each cell when `drawtext` is available. If the filter or font is
  missing, retry without it and retain the row-major cell-to-time mapping from the
  sampling cadence. An unlabelled cell alone does not prove a precise timestamp.
- Restage the video and declare `output_globs=["overview_*.jpg"]` for extraction.
- Load registered overview handles in filename order, up to five per `load_images` call.
  Keep timestamp mappings in the accompanying text and use a neutral viewing goal in
  `purpose`. Use the sheets to locate scenes, cuts and promising ranges; re-extract
  important moments at full size for small text, faces, brief objects or fast motion.
- This usually reduces image blocks and tool feedback, but it does not guarantee a fixed visual-token reduction: providers may tile a large image internally. Never trade away evidence merely to minimize token count.

### 4. Deep-read selected moments at original frame size

After reviewing the contact sheet or sheets, extract only the two to five moments needed to answer the question. For a specific-time question, obvious small text, or very short video, you may skip the overview and go directly here.

```
ffmpeg -hide_banner -loglevel error -y -i inputs/source.mp4 -ss 00:00:05 -frames:v 1 t_005s.jpg
```

- Choose no more than five explicit timestamps using `-ss HH:MM:SS`. Put the timestamp in each filename, such as `t_000s.jpg`, `t_005s.jpg`, or `t_01m20s.jpg`, and declare `output_globs=["t_*.jpg"]`.
- If scene detection is useful, use it only to discover candidate moments. Read the reported presentation timestamps, then re-extract selected moments with explicit `-ss` commands and timestamped filenames. A numbered scene frame with no known timestamp is not sufficient evidence for a timeline claim.
- Success is only `status=completed` with `artifact_status=registered` and real `gen_*` handles. An `exit_code=0` without registration is not a deliverable.
- Prefer `-hide_banner -loglevel error -y` so successful runs stay clean and failures still return the error. Write outputs directly in the managed current directory; no Python helper or extra output directory is required.

### 5. Load the frames into the multimodal round

Call `load_images` with the exact `gen_*` handles from `generated_resources` (up to 5), e.g.:

```
{"type": "load_images", "targets": ["gen_001", "gen_002", "gen_003"], "purpose": "查看视频关键帧内容"}
```

Loaded pixels enter the next model request. Track the successfully loaded handles;
an `unresolved` frame is not visual evidence. If loading fails, use its feedback to
repair the input or explain the gap, rather than describing an unseen frame.

### 6. Audio evidence when the question needs it

- If the question is about speech, dialogue, subtitles, or lyrics, select an actually available transcription capability and follow its descriptor for the video handle (or an extracted `gen_*` audio). If no transcription capability is available, state that audio evidence is unavailable; do not invent a tool name or transcript.
- If ffprobe showed no audio stream, do not invent dialogue; say the video has no audio track.
- If transcription fails, answer from frames only and state that the spoken content could not be verified.

### 7. Answer with the evidence

Inspect the relevant segments needed for the requested answer, then combine loaded frames, timestamps and any transcript. State sampling and audio limits or failures; a sparse overview does not prove nothing happened between frames. Reply naturally without reciting pipeline mechanics.

## Memory and reload

Tool rounds (skill loading, execution, material loading, and available transcription) are recorded in order. If a later question in this session needs the same evidence (frame handles, transcript, or ffprobe results), reopen it with `open_memory` instead of re-extracting. Do not put video bytes, embedded image data, or host paths into replies.

## Failure handling

- A required capability or `ffmpeg`/`ffprobe` is unavailable: identify the missing dependency and use only evidence actually obtained.
- `failed`/`timed_out`/`cancelled` run: report what failed and inspect any returned artifacts;
  do not assume either that every requested frame exists or that no files were written.
- Corrupt or undecodable video: structured failure, no invented content.
- No audio track or failed transcript: answer from frames and mark the audio boundary.
- Registration failed with no `gen_*` handles: inspect the actual files and registration
  feedback; register usable frames through an available file tool or repair the command.
