"""Stable model-facing references in the existing instance database."""
from __future__ import annotations

import re


REFERENCE_KINDS = frozenset({"cmd", "task", "page", "rev", "mem", "goal", "question", "rule", "memory", "source", "match"})
_REFERENCE = re.compile(r"(" + "|".join(sorted(REFERENCE_KINDS)) + r")([1-9][0-9]*)\Z")


class ToolReferenceRecordsMixin:
    def copy_memory_references(self, *, source_scope: str, target_scope: str) -> None:
        """Retain inherited memN labels; native target storage enforces readability."""
        if source_scope == target_scope:
            raise ValueError("memory_reference_fork_scope_required")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute("SELECT kind,number,target FROM host_tool_references WHERE scope=? AND kind IN ('mem','memory','source')",
                (source_scope,)).fetchall()
            for row in rows:
                old = connection.execute("SELECT number,target FROM host_tool_references WHERE scope=? AND kind=? AND (number=? OR target=?)",
                    (target_scope,row['kind'],row['number'],row['target'])).fetchone()
                if old is not None and (old['target'] != row['target'] or old['number'] != row['number']):
                    raise ValueError("memory_reference_fork_conflict")
                connection.execute("INSERT OR IGNORE INTO host_tool_references(scope,kind,number,target) VALUES(?,?,?,?)",
                    (target_scope,row['kind'],row['number'],row['target']))

    def tool_reference(self, *, scope: str, kind: str, target: str) -> str:
        if not scope or kind not in REFERENCE_KINDS or not target:
            raise ValueError("tool_reference_identity_required")
        key = (scope, kind, target)
        lookup = "SELECT number FROM host_tool_references WHERE scope=? AND kind=? AND target=?"
        with self._connect() as connection:
            # Published mappings are immutable. Reusing one (e.g. rendering a
            # goal) must not wait for the writer held by unrelated work.
            row = connection.execute(lookup, key).fetchone()
            if row is not None:
                return kind + str(row["number"])
            connection.execute("BEGIN IMMEDIATE")
            # A concurrent allocator or fork may have filled the miss.
            row = connection.execute(lookup, key).fetchone()
            if row is not None:
                return kind + str(row["number"])
            number = connection.execute("SELECT COALESCE(MAX(number),0)+1 FROM host_tool_references WHERE scope=? AND kind=?",
                (scope, kind)).fetchone()[0]
            connection.execute("INSERT INTO host_tool_references(scope,kind,number,target) VALUES(?,?,?,?)",
                (scope, kind, number, target))
        return kind + str(number)

    def resolve_tool_reference(self, *, scope: str, reference: str, kind: str) -> str | None:
        match = _REFERENCE.fullmatch(reference)
        if match is None or match[1] != kind:
            return None
        # Avoid accepting an unbounded integer through SQLite's int64 binding.
        number = int(match[2]) if len(match[2]) <= 18 else 0
        reader = getattr(self, "_read_connect", self._connect)
        with reader() as connection:
            row = connection.execute("SELECT target FROM host_tool_references WHERE scope=? AND kind=? AND number=?",
                (scope, kind, number)).fetchone()
        return str(row["target"]) if row is not None else None
