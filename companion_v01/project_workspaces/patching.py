"""Count-free patches with ordered, whitespace-tolerant source matching."""
from __future__ import annotations

import difflib
import re
from typing import Any

from .contracts import ProjectWorkspaceError

_PATCH_BEGIN = "*** Begin Patch"

_PATCH_END = "*** End Patch"

_PATCH_FILE_PREFIXES = ("*** Add File:", "*** Delete File:", "*** Update File:")

_PUNCTUATION = str.maketrans({
    **dict.fromkeys("‐‑‒–—―−", "-"),
    **dict.fromkeys("‘’‚‛", "'"),
    **dict.fromkeys("“”„‟", '"'),
    **dict.fromkeys("\u00a0\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000", " "),
})

# Keep untouched records split by str.splitlines() byte-for-byte, including
# uncommon Unicode/control separators; only a truly unterminated line needs a separator.
_LINE_ENDINGS = ("\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")


class ProjectPatchSyntaxMixin:
    @staticmethod
    def _parse_model_patch(text: str) -> list[dict[str, Any]]:
        """Parse the count-free patch language exposed to the model.

        The model states file operations and supplies old/new context, while
        the host derives locations and line counts.  This deliberately avoids
        traditional unified-diff range bookkeeping such as
        ``@@ -12,7 +12,8 @@``: those numbers are useful to ``patch(1)`` but
        are brittle, non-semantic work for a language model.
        """

        lines = text.splitlines(keepends=True)
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines or lines[0].rstrip("\r\n") != _PATCH_BEGIN or lines[-1].rstrip("\r\n") != _PATCH_END:
            raise ProjectWorkspaceError(
                "patch_format_invalid",
                expected="*** Begin Patch ... *** End Patch",
                recommended_action="use_the_count_free_workspace_patch_format",
            )

        patches: list[dict[str, Any]] = []
        index = 1
        end_index = len(lines) - 1
        while index < end_index:
            line = lines[index].rstrip("\r\n")
            if not line.strip():
                index += 1
                continue
            operation, source_path, path = _parse_file_header(line, index)
            hunks: list[dict[str, Any]] = []
            content = ""
            index += 1

            if operation == "update" and index < end_index and lines[index].startswith("*** Move to:"):
                path = lines[index].rstrip("\r\n")[len("*** Move to:") :].strip()
                if not path:
                    raise ProjectWorkspaceError("patch_path_missing", line=index + 1)
                operation = "rename"
                index += 1

            if operation == "create":
                content, index = _parse_added_content(lines, index, end_index, path=path)
            elif operation == "delete":
                if index < end_index and not lines[index].startswith(_PATCH_FILE_PREFIXES):
                    raise ProjectWorkspaceError(
                        "patch_delete_has_body",
                        path=path,
                        line=index + 1,
                        recommended_action="delete_file_headers_do_not_need_file_contents",
                    )
            else:
                hunks, index = _parse_update_hunks(lines, index, end_index, source_path=source_path)
                if operation == "update" and not hunks:
                    raise ProjectWorkspaceError(
                        "patch_update_missing_hunk",
                        path=source_path,
                        recommended_action="add_an_at_at_hunk_or_use_a_move_for_a_content_preserving_rename",
                    )
                if operation == "update" and not any(
                    raw.startswith(("+", "-")) for hunk in hunks for raw in hunk["lines"]
                ):
                    raise ProjectWorkspaceError(
                        "patch_update_has_no_changes",
                        path=source_path,
                        recommended_action="include_an_edit_after_the_context_or_remove_this_update_section",
                    )
            patches.append(
                {
                    "operation": operation,
                    "old_path": source_path,
                    "path": path,
                    "hunks": hunks,
                    **({"content": content} if operation == "create" else {}),
                }
            )
        if not patches:
            raise ProjectWorkspaceError(
                "patch_has_no_file_changes",
                recommended_action="add_at_least_one_file_operation_between_the_patch_markers",
            )
        paths = [item["path"] for item in patches]
        paths.extend(
            item["old_path"]
            for item in patches
            if item.get("old_path") and item.get("old_path") != item.get("path")
        )
        if len(paths) != len(set(paths)):
            raise ProjectWorkspaceError("duplicate_patch_target")
        return patches

    @staticmethod
    def _apply_hunks(original: str, hunks: list[dict[str, Any]], *, path: str) -> str:
        if not hunks:
            return original
        source = original.splitlines(keepends=True)
        source_text = [line.rstrip("\r\n") for line in source]
        newline = "\r\n" if "\r\n" in original else "\n"
        output: list[str] = []
        cursor = 0
        after_navigation = False

        for hunk_index, hunk in enumerate(hunks, start=1):
            old_lines = [
                raw[1:].rstrip("\r\n")
                for raw in hunk["lines"]
                if raw[0] in {" ", "-"}
            ]
            anchor = str(hunk.get("anchor") or "")
            search_start = cursor
            if anchor:
                anchor_start = _find_sequence(source_text, [anchor], cursor)
                if anchor_start is None:
                    extra: dict[str, Any] = {}
                    if hunk_index < len(hunks):
                        extra["remaining_hunks_unchecked"] = len(hunks) - hunk_index
                    raise ProjectWorkspaceError(
                        "hunk_not_applicable",
                        path=path,
                        hunk=hunk_index,
                        mismatch="anchor_not_found",
                        anchor=anchor,
                        **_similar_context(source, [anchor], search_start=cursor, path=path),
                        **extra,
                        recommended_action="use_the_returned_source_context_to_correct_the_anchor; no_files_changed",
                    )
                search_start = anchor_start + 1

            if old_lines:
                start = _find_sequence(source_text, old_lines, search_start, eof=hunk.get("end_of_file", False))
                if start is None:
                    extra = {}
                    if hunk_index < len(hunks):
                        extra["remaining_hunks_unchecked"] = len(hunks) - hunk_index
                    raise ProjectWorkspaceError(
                        "hunk_not_applicable",
                        path=path,
                        hunk=hunk_index,
                        mismatch="context_not_found",
                        **_similar_context(
                            source,
                            old_lines,
                            search_start=search_start,
                            path=path,
                            eof=bool(hunk.get("end_of_file", False)),
                        ),
                        **extra,
                        recommended_action="use_the_returned_source_context_to_correct_the_hunk; no_files_changed",
                    )
            else:
                # A context-only section positions the following insertion.
                # Without that navigation or an anchor, a pure addition appends.
                start = search_start if (anchor or after_navigation) and not hunk.get("end_of_file") else len(source)
            if start < cursor or start > len(source):
                raise ProjectWorkspaceError(
                    "hunk_not_applicable",
                    path=path,
                    hunk=hunk_index,
                    mismatch="invalid_insertion_point",
                    recommended_action="reread_the_target_region_and_regenerate_the_hunk",
                )
            output.extend(source[cursor:start])
            cursor = start
            for raw in hunk["lines"]:
                marker = raw[0]
                body = raw[1:]
                body_without_eol = body.rstrip("\r\n")
                if marker in {" ", "-"}:
                    if marker == " ":
                        output.append(source[cursor])
                    cursor += 1
                elif marker == "+":
                    has_eol = body.endswith(("\n", "\r"))
                    output.append(body_without_eol + (newline if has_eol else ""))
            after_navigation = all(raw.startswith(" ") for raw in hunk["lines"])
        output.extend(source[cursor:])
        # Patch records are logical lines, even when a context line was the
        # unterminated EOF of the original.  Give such a line a separator if
        # more output follows, rather than gluing the next added line to it.
        for index in range(len(output) - 1):
            if not output[index].endswith(_LINE_ENDINGS):
                output[index] += newline
        # The envelope forces added records to end before the next header;
        # that syntax must not invent an EOF newline for an existing file.
        # Empty sources have no EOF convention, so keep the patch's newline.
        # An explicit empty final record still requires the previous separator.
        if original and output:
            if original.endswith(_LINE_ENDINGS):
                if not output[-1].endswith(_LINE_ENDINGS):
                    output[-1] += newline
            else:
                output[-1] = output[-1].rstrip("\r\n")
        return "".join(output)


_CONTAINMENT_MIN_CHARS = 8
_EXCERPT_MAX_LINES = 12
_EXCERPT_MAX_CHARS = 160


def _containment_candidates(source: list[str], expected: list[str], start: int, *, eof: bool = False) -> list[int]:
    """Positions whose rows contain this fragment-style hunk.

    A single very long row -- a Markdown table row, a minified record -- can
    never equal a fragment quoted from its middle, so every whole-line pass
    above misses it. Containment is the last resort and stays a *line*
    alignment: the hunk still replaces whole rows, so the patch format keeps
    meaning what it says. A fragment that fits more than one position is
    ambiguous and must be reported, never guessed.
    """
    wanted = [line.strip() for line in expected]
    if not wanted or any(not line for line in wanted):
        return []
    if any(len(line) < _CONTAINMENT_MIN_CHARS for line in wanted):
        return []
    last = len(source) - len(wanted)
    if last < 0:
        return []
    found = []
    for candidate in range(max(start, 0), last + 1):
        if eof and candidate != last:
            continue
        if all(line in source[candidate + offset] for offset, line in enumerate(wanted)):
            found.append(candidate)
    return found


def _find_sequence(source: list[str], expected: list[str], start: int, *, eof: bool = False) -> int | None:
    """DSH/Codex matching order: exact, rstrip, strip, common punctuation.

    Finish each pass before relaxing it; repeated text uses the first match
    after the cursor. An EOF marker narrows the search to the file's tail.
    A unique fragment of a long row is accepted last, so a one-line record
    stays editable without weakening the earlier passes.
    """
    last = len(source) - len(expected)
    positions = range(max(start, last) if eof else start, last + 1)
    for normalize in (lambda value: value, str.rstrip, str.strip,
                      lambda value: value.strip().translate(_PUNCTUATION)):
        wanted = [normalize(line) for line in expected]
        for candidate in positions:
            if all(normalize(source[candidate + offset]) == line for offset, line in enumerate(wanted)):
                return candidate
    contained = _containment_candidates(source, expected, start, eof=eof)
    return contained[0] if len(contained) == 1 else None


def _diff_centered_pair(
    expected_line: str,
    actual_line: str,
    limit: int = _EXCERPT_MAX_CHARS,
) -> tuple[str, str, int, bool]:
    if len(expected_line) <= limit and len(actual_line) <= limit:
        return expected_line, actual_line, 1, False
    common = 0
    max_common = min(len(expected_line), len(actual_line))
    while common < max_common and expected_line[common] == actual_line[common]:
        common += 1
    start = 0 if common < limit - 20 else max(0, common - 40)
    exp_slice = expected_line[start : start + limit]
    act_slice = actual_line[start : start + limit]
    truncated = start > 0 or len(expected_line) > start + limit or len(actual_line) > start + limit
    return exp_slice, act_slice, start + 1, truncated


def _bounded_window(total: int, center: int | None, length: int, *, floor: int = 0) -> tuple[int, int]:
    if length <= _EXCERPT_MAX_LINES:
        return floor, min(total, floor + max(3, length))
    if center is not None and center - floor >= 9:
        span_end = min(total, max(center + 4, floor + length))
        win_start = max(floor, min(center - 5, max(floor, span_end - _EXCERPT_MAX_LINES)))
        return win_start, min(total, win_start + _EXCERPT_MAX_LINES)
    return floor, min(total, floor + _EXCERPT_MAX_LINES)


def _candidate_starts(wanted_match: list[str], norm_match: list[str], *, search_start: int) -> list[int]:
    if not wanted_match or not norm_match:
        return []
    non_empty_count = sum(1 for line in wanted_match if line)

    def collect(segment: list[str], offset: int) -> tuple[dict[int, int], dict[int, int]]:
        if not segment:
            return {}, {}
        scores: dict[int, int] = {}
        max_chars: dict[int, int] = {}
        for block in difflib.SequenceMatcher(lambda line: not line, wanted_match, segment).get_matching_blocks():
            if block.size > 0:
                cand = max(0, offset + block.b - block.a)
                scores[cand] = scores.get(cand, 0) + block.size
                max_chars[cand] = max(max_chars.get(cand, 0), *(len(wanted_match[i]) for i in range(block.a, block.a + block.size)))
        return scores, max_chars

    in_range_scores, in_range_chars = collect(norm_match[search_start:], search_start)
    before_scores, before_chars = collect(norm_match[:search_start], 0) if search_start > 0 else ({}, {})
    combined: dict[int, int] = dict(before_scores)
    combined_chars: dict[int, int] = dict(before_chars)
    for cand, score in in_range_scores.items():
        combined[cand] = max(combined.get(cand, 0), score)
    for cand, chars in in_range_chars.items():
        combined_chars[cand] = max(combined_chars.get(cand, 0), chars)

    max_in_range = max(in_range_scores.values(), default=0)
    fallback_ranks: dict[int, tuple[int, float, int, int]] = {}
    if not combined or (search_start < len(norm_match) and max_in_range < 2):
        non_empty = [(idx, line) for idx, line in enumerate(wanted_match) if line]
        long_non_empty = [(idx, line) for idx, line in non_empty if len(line) >= _CONTAINMENT_MIN_CHARS]
        needle_pool = long_non_empty or non_empty
        distinct_needles: list[tuple[int, str]] = []
        seen_needles: set[str] = set()
        for idx, line in sorted(needle_pool, key=lambda item: (-len(item[1]), item[0])):
            if line not in seen_needles:
                seen_needles.add(line)
                distinct_needles.append((idx, line))
            if len(distinct_needles) >= 3:
                break
        unique_norm = list(dict.fromkeys(line for line in norm_match if line))
        for exp_idx, needle in distinct_needles:
            close = set(difflib.get_close_matches(needle, unique_norm, n=5, cutoff=0.6))
            if not close:
                continue
            ratios = {cand: difflib.SequenceMatcher(None, needle, cand).ratio() for cand in close}
            for src_idx, text in enumerate(norm_match):
                if text in close:
                    cand = max(0, src_idx - exp_idx)
                    in_range_rank = 0 if cand >= search_start else 1
                    key = (in_range_rank, -ratios[text], abs(cand - search_start), cand)
                    if cand not in fallback_ranks or key < fallback_ranks[cand]:
                        fallback_ranks[cand] = key

    def rank_key(cand: int) -> tuple[int, float, int, int]:
        score = combined.get(cand, 0)
        in_range = cand >= search_start
        if score > 0:
            if in_range and (score >= 2 or score >= non_empty_count):
                tier = 0
                weight = float(score)
            elif not in_range and score >= max(2, non_empty_count // 2):
                tier = 1
                weight = float(score)
            elif in_range:
                tier = 2
                weight = 1.0 if combined_chars.get(cand, 0) >= _CONTAINMENT_MIN_CHARS else 0.5
            else:
                tier = 3
                weight = float(score)
            fb = fallback_ranks.get(cand)
            if fb is not None and fb[0] == 0 and tier == 2:
                weight = max(weight, -fb[1])
            return (tier, -weight, abs(cand - search_start), cand)
        fb = fallback_ranks[cand]
        tier = 2 if fb[0] == 0 else 4
        return (tier, fb[1], fb[2], fb[3])

    all_cands = set(combined) | set(fallback_ranks)
    ordered = sorted(all_cands, key=rank_key)
    dedup_gap = max(2, len(wanted_match) // 2)
    chosen: list[int] = []
    for cand in ordered:
        if any(abs(cand - prev) <= dedup_gap for prev in chosen):
            continue
        chosen.append(cand)
        if len(chosen) >= 2:
            break
    return chosen


def _first_divergence(
    wanted_match: list[str],
    norm_match: list[str],
    expected_raw: list[str],
    actual_raw: list[str],
    *,
    start: int,
) -> dict[str, Any] | None:
    if not wanted_match or not norm_match:
        if wanted_match and not norm_match:
            exp_text = expected_raw[0]
            return {
                "kind": "delete",
                "expected_line": 1,
                "actual_line": 1,
                "expected_end_line": len(wanted_match),
                "actual_end_line": 1,
                "expected_text": exp_text[:_EXCERPT_MAX_CHARS],
                "actual_text": "",
                **({"preview_truncated": True} if len(exp_text) > _EXCERPT_MAX_CHARS else {}),
            }
        return None
    slack = max(8, len(wanted_match) // 2)
    slice_end = min(len(norm_match), start + len(wanted_match) + slack)
    actual_slice = norm_match[start:slice_end]
    opcodes = difflib.SequenceMatcher(None, wanted_match, actual_slice).get_opcodes()
    for index, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            continue
        if tag == "insert" and (
            i1 == len(wanted_match)
            or (i1 == 0 and index + 1 < len(opcodes) and opcodes[index + 1][0] == "equal")
        ):
            continue
        exp_idx = min(i1, len(wanted_match) - 1)
        act_idx = min(start + j1, len(actual_raw) - 1)
        if tag == "replace":
            exp_text, act_text, start_col, truncated = _diff_centered_pair(
                expected_raw[exp_idx], actual_raw[act_idx],
            )
            if index == len(opcodes) - 1 and (j2 - j1) > (i2 - i1):
                act_end_idx = min(len(actual_raw) - 1, start + j1 + (i2 - i1) - 1)
            else:
                act_end_idx = min(len(actual_raw) - 1, start + max(j1, j2 - 1))
            mismatch: dict[str, Any] = {
                "kind": "replace",
                "expected_line": exp_idx + 1,
                "actual_line": act_idx + 1,
                "expected_end_line": i2,
                "actual_end_line": act_end_idx + 1,
                "expected_text": exp_text,
                "actual_text": act_text,
            }
            if truncated:
                mismatch["preview_truncated"] = True
                if start_col > 1:
                    mismatch["preview_start_column"] = start_col
            return mismatch
        if tag == "delete":
            exp_text = expected_raw[exp_idx]
            act_pos = min(len(actual_raw), start + j1 + 1)
            mismatch = {
                "kind": "delete",
                "expected_line": exp_idx + 1,
                "actual_line": act_pos,
                "expected_end_line": i2,
                "actual_end_line": act_pos,
                "expected_text": exp_text[:_EXCERPT_MAX_CHARS],
                "actual_text": "",
            }
            if len(exp_text) > _EXCERPT_MAX_CHARS:
                mismatch["preview_truncated"] = True
            return mismatch
        act_text = actual_raw[act_idx]
        mismatch = {
            "kind": "insert",
            "expected_line": min(len(wanted_match), i1 + 1),
            "actual_line": act_idx + 1,
            "expected_end_line": min(len(wanted_match), i1 + 1),
            "actual_end_line": min(len(actual_raw), start + j2),
            "expected_text": "",
            "actual_text": act_text[:_EXCERPT_MAX_CHARS],
        }
        if len(act_text) > _EXCERPT_MAX_CHARS:
            mismatch["preview_truncated"] = True
        return mismatch
    return None


def _similar_context(
    source: list[str],
    expected: list[str],
    *,
    search_start: int,
    path: str = "",
    eof: bool = False,
) -> dict[str, Any]:
    """Locate likely source for repair, without treating similarity as permission to write."""
    actual = [line.rstrip("\r\n") for line in source]
    expected_raw = [line.rstrip("\r\n") for line in expected]
    norm_match = [line.strip().translate(_PUNCTUATION) for line in actual]
    wanted_match = [line.strip().translate(_PUNCTUATION) for line in expected_raw]

    starts = _candidate_starts(wanted_match, norm_match, search_start=search_start)
    regions: list[dict[str, Any]] = []
    primary_mismatch: dict[str, Any] | None = None
    eof_mismatch = False
    for idx, start in enumerate(starts):
        mismatch = _first_divergence(wanted_match, norm_match, expected_raw, actual, start=start)
        if mismatch is None and eof and start >= search_start and start + len(expected_raw) < len(actual):
            eof_mismatch = True
        if primary_mismatch is None and mismatch is not None and (idx == 0 or start >= search_start):
            primary_mismatch = mismatch
        act_center = max(0, int(mismatch["actual_line"]) - 1) if mismatch is not None else None
        win_start, win_end = _bounded_window(len(actual), act_center, len(expected_raw), floor=start)
        region: dict[str, Any] = {
            "start_line": win_start + 1,
            "before_search_start": start < search_start,
            "context": [
                {
                    "line": index + 1,
                    "text": actual[index][:_EXCERPT_MAX_CHARS],
                    "preview_truncated": len(actual[index]) > _EXCERPT_MAX_CHARS,
                }
                for index in range(win_start, win_end)
            ],
            "context_truncated": win_start > start or win_end < min(len(actual), start + len(expected_raw)),
        }
        if win_start > start:
            region["alignment_start_line"] = start + 1
        regions.append(region)

    candidates_pool = sorted(
        {line.strip() for line in expected_raw if len(line.strip()) >= _CONTAINMENT_MIN_CHARS},
        key=len,
        reverse=True,
    )
    if not candidates_pool:
        fallback_frag = max((line.strip() for line in expected_raw), key=len, default="")
        candidates_pool = [fallback_frag] if fallback_frag else []
    contained: list[dict[str, Any]] = []
    for fragment in candidates_pool:
        hits: list[tuple[int, int, dict[str, Any]]] = []
        for index, raw_line in enumerate(actual):
            pos = raw_line.find(fragment)
            if pos < 0:
                continue
            if len(raw_line) > _EXCERPT_MAX_CHARS and pos + len(fragment) > _EXCERPT_MAX_CHARS:
                col_start = max(0, min(pos - 40, len(raw_line) - _EXCERPT_MAX_CHARS))
            else:
                col_start = 0
            entry: dict[str, Any] = {
                "line": index + 1,
                "line_chars": len(raw_line),
                "text": raw_line[col_start : col_start + _EXCERPT_MAX_CHARS],
                "preview_truncated": len(raw_line) > _EXCERPT_MAX_CHARS,
            }
            if col_start > 0:
                entry["preview_start_column"] = col_start + 1
            if index < search_start:
                entry["before_search_start"] = True
            hits.append((0 if index >= search_start else 1, index, entry))
        if hits:
            hits.sort(key=lambda item: (item[0], item[1]))
            contained = [item[2] for item in hits[:5]]
            break

    exp_center = max(0, int(primary_mismatch["expected_line"]) - 1) if primary_mismatch is not None else None
    exp_win_start, exp_win_end = _bounded_window(len(expected_raw), exp_center, len(expected_raw))

    truncated = len(expected_raw) > _EXCERPT_MAX_LINES or any(
        len(line) > _EXCERPT_MAX_CHARS for line in expected_raw[exp_win_start:exp_win_end]
    )
    facts: dict[str, Any] = {
        "search_start_line": search_start + 1,
        "similar_regions": regions,
        "expected_context": [line[:_EXCERPT_MAX_CHARS] for line in expected_raw[exp_win_start:exp_win_end]],
        "expected_context_truncated": truncated,
        "substring_candidates": contained,
        "files_changed": False,
    }
    if expected_raw:
        facts["expected_context_start_line"] = exp_win_start + 1
    if primary_mismatch is not None:
        facts["first_mismatch"] = primary_mismatch
    if eof_mismatch:
        facts["eof_mismatch"] = True
    if path:
        if actual:
            center_line: int | None = None
            if primary_mismatch is not None:
                center_line = int(primary_mismatch["actual_line"])
            elif regions:
                center_line = int(regions[0]["start_line"])
            elif contained:
                center_line = int(contained[0]["line"])
            clamped_center = max(1, min(len(actual), center_line if center_line is not None else (search_start + 1)))
            read_start = max(1, clamped_center - 15)
            read_count = max(1, min(max(30, len(expected_raw) + 10), 200, len(actual) - read_start + 1))
        else:
            read_start = 1
            read_count = 1
        facts["suggested_read"] = {
            "action": "read",
            "path": path,
            "start_line": read_start,
            "line_count": read_count,
        }
    if truncated:
        facts["expected_context_note"] = (
            "the quoted context above is shortened; use suggested_read with project_inspect to read the target range"
            if path
            else "the quoted context above is shortened; read the file to see the full line"
        )
    return facts


def _parse_file_header(line: str, index: int) -> tuple[str, str | None, str]:
    operation = ""
    source_path: str | None = None
    path = ""
    if line.startswith("*** Add File:"):
        operation = "create"
        path = line[len("*** Add File:") :].strip()
    elif line.startswith("*** Delete File:"):
        operation = "delete"
        source_path = line[len("*** Delete File:") :].strip()
        path = source_path
    elif line.startswith("*** Update File:"):
        operation = "update"
        source_path = line[len("*** Update File:") :].strip()
        path = source_path
    else:
        raise ProjectWorkspaceError(
            "patch_file_header_expected",
            line=index + 1,
            found=line[:160],
            expected="*** Add File, *** Delete File, or *** Update File",
            recommended_action="start_each_file_change_with_a_patch_file_header",
        )
    if not path:
        raise ProjectWorkspaceError("patch_path_missing", line=index + 1)
    return operation, source_path, path


def _parse_added_content(
    lines: list[str], index: int, end_index: int, *, path: str,
) -> tuple[str, int]:
    content_lines: list[str] = []
    while index < end_index and not lines[index].startswith(_PATCH_FILE_PREFIXES):
        raw = lines[index]
        if not raw.startswith("+"):
            raise ProjectWorkspaceError(
                "patch_add_line_prefix_missing",
                path=path,
                line=index + 1,
                found=raw.rstrip("\r\n")[:160],
                expected="prefix every new file line with +",
                recommended_action="prefix_each_added_line_with_plus",
            )
        content_lines.append(raw[1:])
        index += 1
    content = "".join(content_lines)
    return content, index


def _parse_update_hunks(
    lines: list[str], index: int, end_index: int, *, source_path: str | None,
) -> tuple[list[dict[str, Any]], int]:
    hunks: list[dict[str, Any]] = []
    while index < end_index and not lines[index].startswith(_PATCH_FILE_PREFIXES):
        header = lines[index].rstrip("\r\n")
        has_header = header.startswith("@@")
        if not has_header and (hunks or (header and not header.startswith((" ", "+", "-")))):
            raise ProjectWorkspaceError(
                "patch_hunk_header_expected",
                path=source_path,
                line=index + 1,
                found=header[:160],
                expected="@@ or @@ <anchor line>; the first hunk may omit @@",
                recommended_action="start_each_update_hunk_with_at_at",
            )
        if re.match(r"^@@\s+-\d", header):
            raise ProjectWorkspaceError(
                "patch_numeric_range_not_allowed",
                path=source_path,
                line=index + 1,
                found=header[:160],
                expected="@@ or @@ <anchor line>",
                recommended_action="remove_the_old_and_new_line_ranges_from_the_hunk_header",
            )
        # Remove only the syntax separator, not indentation/trailing spaces
        # belonging to the exact source line used as the anchor.
        anchor = (header[3:] if header.startswith("@@ ") else header[2:]) if has_header else ""
        hunk = {"anchor": anchor, "lines": []}
        if has_header:
            index += 1
        while (
            index < end_index
            and not lines[index].startswith(_PATCH_FILE_PREFIXES)
            and not lines[index].startswith("@@")
        ):
            raw = lines[index]
            if raw.rstrip("\r\n") == "*** End of File":
                hunk["end_of_file"] = True
                index += 1
                while index < end_index and not lines[index].strip():
                    index += 1
                break
            if not raw.rstrip("\r\n"):
                raw = " " + raw
            if not raw.startswith((" ", "+", "-")):
                raise ProjectWorkspaceError(
                    "patch_line_prefix_invalid",
                    path=source_path,
                    line=index + 1,
                    found=raw.rstrip("\r\n")[:160],
                    expected="space for context, - for removed text, or + for added text",
                    recommended_action="prefix_every_hunk_line_with_space_minus_or_plus",
                )
            hunk["lines"].append(raw)
            index += 1
        if not hunk["lines"]:
            raise ProjectWorkspaceError(
                "patch_hunk_empty",
                path=source_path,
                line=index + 1,
                recommended_action="include_context_and_changed_lines_after_the_hunk_header",
            )
        hunks.append(hunk)
    return hunks, index
