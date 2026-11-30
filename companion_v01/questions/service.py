"""Authoritative non-blocking question and human-answer lifecycle validation."""
from __future__ import annotations

import json
import re
import time

MAX_QUESTION_TEXT_LENGTH = 4000
MAX_OPTIONS = 20
MAX_OPTION_LABEL_LENGTH = 1000
MAX_QUESTION_ID_LENGTH = 80
MAX_CUSTOM_LENGTH = 8000
QUESTION_KINDS = frozenset({"single", "multiple", "text"})
QUESTION_STATUSES = frozenset({"pending", "answered", "withdrawn", "closed"})
_FIELDS = frozenset({"prompt", "kind", "options", "allow_custom", "goal_id"})


def _text(value, name, maximum, *, empty=False):
    if not isinstance(value, str) or "\x00" in value or len(value) > maximum or (not empty and not value.strip()):
        raise ValueError(f"question_invalid_{name}")
    return value


def _id(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", value):
        raise ValueError(f"question_invalid_{name}")
    return value


def _revision(value):
    if type(value) is not int or not 1 <= value < 2**63 - 1:
        raise ValueError("question_invalid_revision")
    return value


def _scope(*, profile_user_id, session_id, character_pack_id=""):
    return dict(profile_user_id=_text(profile_user_id, "profile", 256),
                session_id=_text(session_id, "session", 256),
                character_pack_id=_text(character_pack_id, "character", 256, empty=True))


def _timestamp(value):
    value = int(time.time()) if value is None else value
    if type(value) is not int or not 0 <= value < 2**63 - 1:
        raise ValueError("question_invalid_timestamp")
    return value


def _fields(value):
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise ValueError("question_invalid_fields")
    result = dict(value)
    result["prompt"] = _text(result["prompt"], "prompt", MAX_QUESTION_TEXT_LENGTH)
    if not isinstance(result["kind"], str) or result["kind"] not in QUESTION_KINDS:
        raise ValueError("question_invalid_kind")
    if type(result["allow_custom"]) is not bool:
        raise ValueError("question_invalid_allow_custom")
    if result["goal_id"]:
        _id(result["goal_id"], "goal_id")
    elif result["goal_id"] != "":
        raise ValueError("question_invalid_goal_id")
    options = result["options"]
    if not isinstance(options, list) or len(options) > MAX_OPTIONS:
        raise ValueError("question_invalid_options")
    seen = set()
    clean = []
    for option in options:
        if not isinstance(option, dict) or set(option) != {"option_id", "label"}:
            raise ValueError("question_invalid_option")
        option_id = _id(option["option_id"], "option_id")
        if option_id in seen:
            raise ValueError("question_duplicate_option_id")
        seen.add(option_id)
        clean.append(dict(option_id=option_id, label=_text(option["label"], "option_label", MAX_OPTION_LABEL_LENGTH)))
    if (result["kind"] == "text" and clean) or (result["kind"] != "text" and len(clean) < 2):
        raise ValueError("question_invalid_options_for_kind")
    result["options"] = clean
    return result


def _validate_answer(question, selected, custom):
    known = {option["option_id"] for option in question["options"]}
    if any(item not in known for item in selected):
        raise ValueError("question_unknown_option")
    kind = question["kind"]
    if kind == "text":
        if selected or not custom.strip():
            raise ValueError("question_text_answer_required")
    else:
        if custom.strip() and not question["allow_custom"]:
            raise ValueError("question_custom_not_allowed")
        if kind == "single" and len(selected) > 1:
            raise ValueError("question_single_selection_required")
        if not selected and not (question["allow_custom"] and custom.strip()):
            raise ValueError("question_answer_required")


def _event_text(question, answer):
    selected = [option for option in question["options"] if option["option_id"] in answer["selected"]]
    data = dict(question_id=question["question_id"], revision=question["revision"], prompt=question["prompt"],
                answer_id=answer["answer_id"], actor_id=answer["actor_id"], selected=selected, custom=answer["custom"])
    return "人类对已登记问题的回答（仅表示回答，不构成额外工具授权）：\n" + json.dumps(data, ensure_ascii=False)


class QuestionService:
    def __init__(self, *, store):
        self.store = store

    def get(self, question_id, **coords):
        return self.store.get_question(_id(question_id, "id"), **_scope(**coords))

    def get_revision(self, question_id, revision, **coords):
        return self.store.get_question_revision(_id(question_id, "id"), _revision(revision), **_scope(**coords))

    def list_questions(self, *, limit=20, offset=0, include_terminal=True, attention_only=False, **coords):
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError("question_invalid_pagination")
        if type(include_terminal) is not bool:
            raise ValueError("question_invalid_include_terminal")
        if type(attention_only) is not bool:
            raise ValueError("question_invalid_attention_only")
        return self.store.list_questions(limit=limit, offset=offset, include_terminal=include_terminal,
            attention_only=attention_only, **_scope(**coords))

    def publish(self, prompt, kind="single", options=None, allow_custom=False, goal_id="", *, timestamp=None, **coords):
        try:
            scope = _scope(**coords)
            fields = _fields(dict(prompt=prompt, kind=kind, options=[] if options is None else options,
                                  allow_custom=allow_custom, goal_id=goal_id))
            ts = _timestamp(timestamp)
        except ValueError as exc:
            return self._invalid(exc)
        return self.store.create_question(fields=fields, timestamp=ts, **scope)

    def update(self, question_id, expected_revision, changes, *, timestamp=None, **coords):
        try:
            scope = _scope(**coords)
            _id(question_id, "id")
            _revision(expected_revision)
            if not isinstance(changes, dict) or not changes or set(changes) - _FIELDS:
                raise ValueError("question_invalid_changes")
            current = self.store.get_question(question_id, **scope)
            if current is None:
                return {"ok": False, "status": "not_found", "reason": "question_not_found"}
            fields = _fields({**{key: current[key] for key in _FIELDS}, **changes})
            ts = _timestamp(timestamp)
        except ValueError as exc:
            return self._invalid(exc)
        return self.store.change_question(question_id, expected_revision=expected_revision, changes=fields, timestamp=ts, **scope)

    def _finish(self, question_id, expected_revision, status, timestamp, coords):
        try:
            scope = _scope(**coords)
            _id(question_id, "id")
            _revision(expected_revision)
            ts = _timestamp(timestamp)
        except ValueError as exc:
            return self._invalid(exc)
        return self.store.change_question(question_id, expected_revision=expected_revision,
                                          changes={"status": status}, timestamp=ts, **scope)

    def withdraw(self, question_id, expected_revision, *, timestamp=None, **coords):
        return self._finish(question_id, expected_revision, "withdrawn", timestamp, coords)

    def close(self, question_id, expected_revision, *, timestamp=None, **coords):
        return self._finish(question_id, expected_revision, "closed", timestamp, coords)

    def answer(self, question_id, expected_revision, selected, custom, answer_id, actor_id, *, timestamp=None, **coords):
        try:
            scope = _scope(**coords)
            _id(question_id, "id")
            _revision(expected_revision)
            _id(answer_id, "answer_id")
            _text(actor_id, "actor_id", 256)
            _text(custom, "custom", MAX_CUSTOM_LENGTH, empty=True)
            if not isinstance(selected, list) or len(selected) > MAX_OPTIONS:
                raise ValueError("question_invalid_selected")
            for item in selected:
                _id(item, "selected")
            if len(set(selected)) != len(selected):
                raise ValueError("question_duplicate_selected")
            ts = _timestamp(timestamp)
            # Selected IDs form a set, making reordered network retries equivalent.
            return self.store.accept_question_answer(question_id, expected_revision=expected_revision,
                selected=sorted(selected), custom=custom, answer_id=answer_id, actor_id=actor_id, timestamp=ts,
                validate_answer=_validate_answer, make_event=_event_text, **scope)
        except ValueError as exc:
            return self._invalid(exc)

    @staticmethod
    def _invalid(exc):
        return {"ok": False, "status": "invalid", "reason": str(exc)}

    def mark_answer_delivery(self, question_id, answer_id, *, receipt, timestamp=None, **coords):
        """Persist the actual input-submit receipt; never mark model consumption."""
        try:
            scope = _scope(**coords)
            _id(question_id, "id")
            _id(answer_id, "answer_id")
            if not isinstance(receipt, dict):
                raise ValueError("question_invalid_delivery_receipt")
            if "ok" in receipt and type(receipt["ok"]) is not bool:
                raise ValueError("question_invalid_delivery_receipt")
            source_status = receipt.get("status", "")
            if not isinstance(source_status, str):
                raise ValueError("question_invalid_delivery_receipt")
            status = source_status if source_status in {"accepted", "failed", "unknown"} else (
                "accepted" if receipt.get("ok") is True else "failed" if receipt.get("ok") is False else "unknown")
            clean = {"status": status}
            if "ok" in receipt:
                clean["ok"] = receipt["ok"]
            if source_status:
                clean["submission_status"] = _text(source_status, "delivery_status", 120)
            for key in ("reason", "run_id", "control_state"):
                if key in receipt:
                    clean[key] = _text(receipt[key], "delivery_" + key, 256, empty=True)
            ts = _timestamp(timestamp)
        except ValueError as exc:
            return self._invalid(exc)
        return self.store.mark_question_answer_delivery(question_id, answer_id, receipt=clean, timestamp=ts, **scope)
