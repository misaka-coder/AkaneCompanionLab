"""Host in-memory session workspace for capability orchestration.

Holds explicit JSON-serializable state across orchestration executions and
context compactions without coupling to compaction lifecycle, worker memory, or
model-supplied identity strings.

No cross-restart durability is promised by this in-memory store; all indexes
and receipts expose ``durable_across_restart=False`` explicitly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import math
import threading
from typing import Any, Literal

from ..contracts import ToolExecutionContext

JSONValueType = Literal["null", "boolean", "number", "string", "array", "object"]
CommitStatus = Literal["committed", "unchanged", "conflict", "cancelled", "budget_exceeded"]
TransactionState = Literal["active", "committed", "discarded", "cancelled", "conflicted", "failed"]


class WorkspaceError(Exception):
    """Typed workspace error with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code or "workspace_error")
        self.message = str(message or self.code)
        super().__init__(f"{self.code}: {self.message}")


class WorkspaceScopeError(WorkspaceError):
    """Raised when a trusted host scope is missing, invalid, or forged."""


class WorkspaceKeyError(WorkspaceError):
    """Raised when a workspace entry key is invalid."""


class WorkspaceValueError(WorkspaceError):
    """Raised when a workspace value is not strictly JSON-serializable."""


class WorkspaceBudgetExceededError(WorkspaceError):
    """Raised when a configurable workspace budget is exceeded."""

    def __init__(
        self,
        message: str,
        *,
        limit_name: str = "",
        limit: int = 0,
        actual: int = 0,
    ) -> None:
        self.limit_name = limit_name
        self.limit = limit
        self.actual = actual
        super().__init__("workspace_budget_exceeded", message)


class WorkspaceConflictError(WorkspaceError):
    """Raised when committing a transaction hits a concurrent modification."""

    def __init__(self, message: str, *, conflicts: tuple[WorkspaceConflict, ...] = ()) -> None:
        self.conflicts = conflicts
        super().__init__("workspace_conflict", message)


class WorkspaceCancelledError(WorkspaceError):
    """Raised when an operation or commit is aborted due to cancellation."""


class WorkspaceTransactionClosedError(WorkspaceError):
    """Raised when mutating or committing an already finalized transaction."""


def _require_str_field(value: Any, field_name: str) -> str:
    if not isinstance(value, str):
        raise WorkspaceScopeError(
            "workspace_scope_invalid",
            f"Trusted scope field {field_name!r} must be a string.",
        )
    return value.strip()


@dataclass(frozen=True)
class OrchestrationWorkspaceScope:
    """Host-constructed trusted scope binding Bot, character, session and actor.

    Models and orchestration scripts must never supply or override these fields.
    """

    bot_id: str = ""
    character_pack_id: str = ""
    profile_user_id: str = ""
    session_id: str = ""
    agent_id: str = ""
    actor_id: str = ""

    def __post_init__(self) -> None:
        bot_id = _require_str_field(self.bot_id, "bot_id")
        character_pack_id = _require_str_field(self.character_pack_id, "character_pack_id")
        profile_user_id = _require_str_field(self.profile_user_id, "profile_user_id")
        session_id = _require_str_field(self.session_id, "session_id")
        agent_id = _require_str_field(self.agent_id, "agent_id")
        actor_id = _require_str_field(self.actor_id, "actor_id")
        if not session_id and not agent_id:
            raise WorkspaceScopeError(
                "workspace_scope_unbound",
                "Workspace scope requires a non-empty trusted session_id or agent_id.",
            )
        object.__setattr__(self, "bot_id", bot_id)
        object.__setattr__(self, "character_pack_id", character_pack_id)
        object.__setattr__(self, "profile_user_id", profile_user_id)
        object.__setattr__(self, "session_id", session_id)
        object.__setattr__(self, "agent_id", agent_id)
        object.__setattr__(self, "actor_id", actor_id)

    @classmethod
    def from_tool_context(
        cls,
        context: ToolExecutionContext,
        *,
        bot_id: str = "",
        isolate_actor: bool | None = None,
    ) -> "OrchestrationWorkspaceScope":
        """Construct a trusted scope from host ToolExecutionContext."""

        if not isinstance(context, ToolExecutionContext):
            raise WorkspaceScopeError(
                "workspace_scope_invalid",
                "Workspace scope requires a host ToolExecutionContext instance.",
            )
        agent_id = context.agent_session.agent_id if context.agent_session is not None else ""
        session_id = str(context.session_id or "").strip()
        is_shared_group = session_id.startswith("qq_group_shared_")
        if is_shared_group and isolate_actor is False:
            raise WorkspaceScopeError(
                "workspace_group_actor_required",
                "Shared QQ group workspace cannot disable actor isolation.",
            )
        should_isolate_actor = bool(isolate_actor) if isolate_actor is not None else is_shared_group
        actor_id = ""
        if should_isolate_actor:
            req = context.request_context if isinstance(context.request_context, dict) else {}
            actor_id = str(req.get("actor_stable_id") or "").strip()
            if not actor_id:
                raise WorkspaceScopeError(
                    "workspace_group_actor_required",
                    "Actor-isolated workspace context requires a non-empty trusted actor_stable_id.",
                )
        return cls(
            bot_id=bot_id,
            character_pack_id=context.character_pack_id,
            profile_user_id=context.profile_user_id,
            session_id=session_id,
            agent_id=agent_id,
            actor_id=actor_id,
        )

    def identity_tuple(self) -> tuple[str, str, str, str, str, str]:
        return (
            self.bot_id,
            self.character_pack_id,
            self.profile_user_id,
            self.session_id,
            self.agent_id,
            self.actor_id,
        )

    def scope_key(self) -> str:
        """Opaque deterministic scope digest safe for non-secret diagnostics."""

        payload = json.dumps(
            [1, *self.identity_tuple()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _require_scope(scope: Any) -> OrchestrationWorkspaceScope:
    if not isinstance(scope, OrchestrationWorkspaceScope):
        raise WorkspaceScopeError(
            "workspace_scope_invalid",
            "Expected a host-constructed OrchestrationWorkspaceScope.",
        )
    return scope


def _validate_positive_optional_int(value: int | None, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer or None")
    return value


@dataclass(frozen=True)
class WorkspaceBudget:
    """Configurable resource budgets; ``None`` means no artificial limit."""

    max_entries_per_scope: int | None = None
    max_entry_bytes: int | None = None
    max_scope_bytes: int | None = None
    max_key_length: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "max_entries_per_scope",
            _validate_positive_optional_int(self.max_entries_per_scope, "max_entries_per_scope"),
        )
        object.__setattr__(
            self,
            "max_entry_bytes",
            _validate_positive_optional_int(self.max_entry_bytes, "max_entry_bytes"),
        )
        object.__setattr__(
            self,
            "max_scope_bytes",
            _validate_positive_optional_int(self.max_scope_bytes, "max_scope_bytes"),
        )
        object.__setattr__(
            self,
            "max_key_length",
            _validate_positive_optional_int(self.max_key_length, "max_key_length"),
        )


DEFAULT_WORKSPACE_BUDGET = WorkspaceBudget()


@dataclass(frozen=True)
class WorkspaceIndexEntry:
    """Metadata-only workspace entry descriptor; never carries the value body."""

    name: str
    value_type: JSONValueType
    size_bytes: int
    revision: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.value_type,
            "size_bytes": self.size_bytes,
            "revision": self.revision,
        }


@dataclass(frozen=True)
class WorkspaceIndex:
    """Metadata-only listing of a workspace scope for prompt/bridge inspection."""

    scope_key: str
    scope_revision: int
    entries: tuple[WorkspaceIndexEntry, ...]
    total_bytes: int
    entry_count: int
    durable_across_restart: bool = False
    has_uncommitted_changes: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope_key": self.scope_key,
            "scope_revision": self.scope_revision,
            "entry_count": self.entry_count,
            "total_bytes": self.total_bytes,
            "durable_across_restart": self.durable_across_restart,
            "has_uncommitted_changes": self.has_uncommitted_changes,
            "entries": [entry.to_dict() for entry in self.entries],
        }


@dataclass(frozen=True)
class WorkspaceEntry:
    """Full workspace entry returned by explicit ``get_entry`` reads."""

    name: str
    value: Any
    value_type: JSONValueType
    size_bytes: int
    revision: int

    def index_entry(self) -> WorkspaceIndexEntry:
        return WorkspaceIndexEntry(
            name=self.name,
            value_type=self.value_type,
            size_bytes=self.size_bytes,
            revision=self.revision,
        )


@dataclass(frozen=True)
class WorkspaceConflict:
    """Details of one optimistic-concurrency conflict detected at commit time."""

    key: str
    expected_revision: int
    actual_revision: int
    reason: str


@dataclass(frozen=True)
class WorkspaceCommitResult:
    """Structured outcome of committing a workspace transaction."""

    ok: bool
    status: CommitStatus
    scope_revision: int
    committed_keys: tuple[str, ...] = ()
    deleted_keys: tuple[str, ...] = ()
    cleared: bool = False
    conflicts: tuple[WorkspaceConflict, ...] = ()
    error_code: str = ""
    error_message: str = ""
    durable_across_restart: bool = False

    def raise_for_status(self) -> "WorkspaceCommitResult":
        if self.ok:
            return self
        if self.status == "conflict":
            raise WorkspaceConflictError(
                self.error_message or "Workspace commit conflict.",
                conflicts=self.conflicts,
            )
        if self.status == "cancelled":
            raise WorkspaceCancelledError(
                self.error_code or "workspace_cancelled",
                self.error_message or "Workspace transaction was cancelled.",
            )
        if self.status == "budget_exceeded":
            raise WorkspaceBudgetExceededError(
                self.error_message or "Workspace budget exceeded.",
            )
        raise WorkspaceError(self.error_code or "workspace_commit_failed", self.error_message)


@dataclass(frozen=True)
class _StoredEntry:
    """Immutable internal entry storing canonical JSON so snapshots share safely."""

    name: str
    value_type: JSONValueType
    size_bytes: int
    revision: int
    serialized_json: str

    def to_index_entry(self) -> WorkspaceIndexEntry:
        return WorkspaceIndexEntry(
            name=self.name,
            value_type=self.value_type,
            size_bytes=self.size_bytes,
            revision=self.revision,
        )

    def to_entry(self) -> WorkspaceEntry:
        return WorkspaceEntry(
            name=self.name,
            value=json.loads(self.serialized_json),
            value_type=self.value_type,
            size_bytes=self.size_bytes,
            revision=self.revision,
        )


@dataclass
class _ScopeBucket:
    scope_revision: int = 0
    last_clear_revision: int = 0
    entries: dict[str, _StoredEntry] = field(default_factory=dict)


def _validate_key(key: Any, *, budget: WorkspaceBudget) -> str:
    if not isinstance(key, str) or not key or not key.strip():
        raise WorkspaceKeyError(
            "workspace_key_invalid",
            "Workspace key must be a non-empty string.",
        )
    if "\x00" in key:
        raise WorkspaceKeyError(
            "workspace_key_invalid",
            "Workspace key must not contain NUL characters.",
        )
    if budget.max_key_length is not None and len(key) > budget.max_key_length:
        raise WorkspaceKeyError(
            "workspace_key_invalid",
            f"Workspace key length {len(key)} exceeds max_key_length={budget.max_key_length}.",
        )
    return key


def _classify_and_validate_json(value: Any, *, _seen: set[int] | None = None) -> JSONValueType:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "number"
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise WorkspaceValueError(
                "workspace_value_not_json_serializable",
                "JSON numbers must be finite (NaN/Infinity are not allowed).",
            )
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        seen = _seen if _seen is not None else set()
        obj_id = id(value)
        if obj_id in seen:
            raise WorkspaceValueError(
                "workspace_value_not_json_serializable",
                "Circular reference detected in list.",
            )
        seen.add(obj_id)
        try:
            for item in value:
                _classify_and_validate_json(item, _seen=seen)
        finally:
            seen.remove(obj_id)
        return "array"
    if isinstance(value, dict):
        seen = _seen if _seen is not None else set()
        obj_id = id(value)
        if obj_id in seen:
            raise WorkspaceValueError(
                "workspace_value_not_json_serializable",
                "Circular reference detected in object.",
            )
        seen.add(obj_id)
        try:
            for k, v in value.items():
                if not isinstance(k, str):
                    raise WorkspaceValueError(
                        "workspace_value_not_json_serializable",
                        f"JSON object keys must be strings, got {type(k).__name__}.",
                    )
                _classify_and_validate_json(v, _seen=seen)
        finally:
            seen.remove(obj_id)
        return "object"
    raise WorkspaceValueError(
        "workspace_value_not_json_serializable",
        f"Value of type {type(value).__name__} is not strictly JSON-serializable.",
    )


def _encode_json_entry(name: str, value: Any, *, revision: int) -> _StoredEntry:
    value_type = _classify_and_validate_json(value)
    serialized = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    size_bytes = len(serialized.encode("utf-8"))
    return _StoredEntry(
        name=name,
        value_type=value_type,
        size_bytes=size_bytes,
        revision=revision,
        serialized_json=serialized,
    )


def _check_budget_for_entries(entries: dict[str, _StoredEntry], budget: WorkspaceBudget) -> None:
    if budget.max_entries_per_scope is not None and len(entries) > budget.max_entries_per_scope:
        raise WorkspaceBudgetExceededError(
            f"Workspace entry count {len(entries)} exceeds max_entries_per_scope={budget.max_entries_per_scope}.",
            limit_name="max_entries_per_scope",
            limit=budget.max_entries_per_scope,
            actual=len(entries),
        )
    if budget.max_scope_bytes is not None:
        total_bytes = sum(item.size_bytes for item in entries.values())
        if total_bytes > budget.max_scope_bytes:
            raise WorkspaceBudgetExceededError(
                f"Workspace total size {total_bytes} bytes exceeds max_scope_bytes={budget.max_scope_bytes}.",
                limit_name="max_scope_bytes",
                limit=budget.max_scope_bytes,
                actual=total_bytes,
            )


class WorkspaceTransaction:
    """Per-execution snapshot and isolated write set against one workspace scope.

    Reads see the execution's own writes overlaid on the snapshot frozen when
    the transaction opened. Changes stay private until :meth:`commit` succeeds.
    Exceptions, explicit :meth:`discard`, or cancellation drop all pending writes.
    """

    def __init__(
        self,
        *,
        store: "OrchestrationWorkspaceStore",
        scope: OrchestrationWorkspaceScope,
        base_scope_revision: int,
        snapshot: dict[str, _StoredEntry],
        execution_id: str = "",
        cancel_requested: Callable[[], bool] | None = None,
    ) -> None:
        self._store = store
        self._scope = scope
        self._base_scope_revision = base_scope_revision
        self._snapshot = snapshot
        self._execution_id = str(execution_id or "")
        self._cancel_requested = cancel_requested
        self._pending_writes: dict[str, _StoredEntry] = {}
        self._pending_deletes: set[str] = set()
        self._cleared = False
        self._state: TransactionState = "active"
        self._lock = threading.RLock()

    @property
    def scope(self) -> OrchestrationWorkspaceScope:
        return self._scope

    @property
    def execution_id(self) -> str:
        return self._execution_id

    @property
    def base_scope_revision(self) -> int:
        return self._base_scope_revision

    @property
    def state(self) -> TransactionState:
        with self._lock:
            return self._state

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._state == "active"

    def _is_cancel_requested(self) -> bool:
        if self._cancel_requested is None:
            return False
        return bool(self._cancel_requested())

    def _require_active(self) -> None:
        if self._state != "active":
            raise WorkspaceTransactionClosedError(
                "workspace_transaction_closed",
                f"Workspace transaction is already {self._state}.",
            )

    def _effective_entry(self, key: str) -> _StoredEntry | None:
        if key in self._pending_writes:
            return self._pending_writes[key]
        if key in self._pending_deletes or self._cleared:
            return None
        return self._snapshot.get(key)

    def _effective_entries(self) -> dict[str, _StoredEntry]:
        if self._cleared:
            return dict(self._pending_writes)
        merged = dict(self._snapshot)
        for deleted in self._pending_deletes:
            merged.pop(deleted, None)
        merged.update(self._pending_writes)
        return merged

    def _has_pending_changes(self) -> bool:
        return self._cleared or bool(self._pending_writes) or bool(self._pending_deletes)

    def has(self, key: str) -> bool:
        valid_key = _validate_key(key, budget=self._store.budget)
        with self._lock:
            self._require_active()
            return self._effective_entry(valid_key) is not None

    def get(self, key: str, default: Any = None) -> Any:
        valid_key = _validate_key(key, budget=self._store.budget)
        with self._lock:
            self._require_active()
            entry = self._effective_entry(valid_key)
            if entry is None:
                return default
            return json.loads(entry.serialized_json)

    def get_entry(self, key: str) -> WorkspaceEntry | None:
        valid_key = _validate_key(key, budget=self._store.budget)
        with self._lock:
            self._require_active()
            entry = self._effective_entry(valid_key)
            return entry.to_entry() if entry is not None else None

    def list(self) -> WorkspaceIndex:
        with self._lock:
            self._require_active()
            merged = self._effective_entries()
            entries = tuple(
                merged[k].to_index_entry()
                for k in sorted(merged)
            )
            total_bytes = sum(item.size_bytes for item in entries)
            return WorkspaceIndex(
                scope_key=self._scope.scope_key(),
                scope_revision=self._base_scope_revision,
                entries=entries,
                total_bytes=total_bytes,
                entry_count=len(entries),
                durable_across_restart=False,
                has_uncommitted_changes=self._has_pending_changes(),
            )

    def set(
        self,
        key: str,
        value: Any,
        *,
        expected_revision: int | None = None,
    ) -> WorkspaceIndexEntry:
        budget = self._store.budget
        valid_key = _validate_key(key, budget=budget)
        encoded = _encode_json_entry(valid_key, value, revision=0)
        if budget.max_entry_bytes is not None and encoded.size_bytes > budget.max_entry_bytes:
            raise WorkspaceBudgetExceededError(
                f"Workspace entry {valid_key!r} size {encoded.size_bytes} bytes exceeds max_entry_bytes={budget.max_entry_bytes}.",
                limit_name="max_entry_bytes",
                limit=budget.max_entry_bytes,
                actual=encoded.size_bytes,
            )
        with self._lock:
            self._require_active()
            current = self._effective_entry(valid_key)
            current_rev = current.revision if current is not None else 0
            if expected_revision is not None and expected_revision != current_rev:
                raise WorkspaceConflictError(
                    f"Key {valid_key!r} revision mismatch: expected {expected_revision}, saw {current_rev}.",
                    conflicts=(
                        WorkspaceConflict(
                            key=valid_key,
                            expected_revision=expected_revision,
                            actual_revision=current_rev,
                            reason="expected_revision_mismatch",
                        ),
                    ),
                )
            projected = self._effective_entries()
            projected[valid_key] = encoded
            _check_budget_for_entries(projected, budget)
            self._pending_deletes.discard(valid_key)
            self._pending_writes[valid_key] = encoded
            return encoded.to_index_entry()

    def delete(
        self,
        key: str,
        *,
        expected_revision: int | None = None,
    ) -> bool:
        valid_key = _validate_key(key, budget=self._store.budget)
        with self._lock:
            self._require_active()
            current = self._effective_entry(valid_key)
            current_rev = current.revision if current is not None else 0
            if expected_revision is not None and expected_revision != current_rev:
                raise WorkspaceConflictError(
                    f"Key {valid_key!r} revision mismatch: expected {expected_revision}, saw {current_rev}.",
                    conflicts=(
                        WorkspaceConflict(
                            key=valid_key,
                            expected_revision=expected_revision,
                            actual_revision=current_rev,
                            reason="expected_revision_mismatch",
                        ),
                    ),
                )
            existed = current is not None
            self._pending_writes.pop(valid_key, None)
            if not self._cleared and valid_key in self._snapshot:
                self._pending_deletes.add(valid_key)
            return existed

    def clear(self) -> int:
        with self._lock:
            self._require_active()
            count = len(self._effective_entries())
            self._cleared = True
            self._pending_writes.clear()
            self._pending_deletes.clear()
            return count

    def discard(self) -> None:
        """Drop all uncommitted writes. Idempotent on already finalized transactions."""

        with self._lock:
            if self._state != "active":
                return
            self._pending_writes.clear()
            self._pending_deletes.clear()
            self._cleared = False
            self._state = "discarded"

    def commit(self, *, raise_on_error: bool = False) -> WorkspaceCommitResult:
        """Atomically publish the write set if uncancelled and conflict-free."""

        with self._lock:
            self._require_active()
            if self._is_cancel_requested():
                self._pending_writes.clear()
                self._pending_deletes.clear()
                self._cleared = False
                self._state = "cancelled"
                result = WorkspaceCommitResult(
                    ok=False,
                    status="cancelled",
                    scope_revision=self._store.scope_revision(self._scope),
                    error_code="workspace_cancelled",
                    error_message="Workspace transaction was cancelled before commit; changes discarded.",
                )
                return result.raise_for_status() if raise_on_error else result

            result = self._store._commit_transaction(self)
            if result.ok:
                self._state = "committed"
            elif result.status == "conflict":
                self._pending_writes.clear()
                self._pending_deletes.clear()
                self._cleared = False
                self._state = "conflicted"
            elif result.status == "cancelled":
                self._pending_writes.clear()
                self._pending_deletes.clear()
                self._cleared = False
                self._state = "cancelled"
            else:
                self._pending_writes.clear()
                self._pending_deletes.clear()
                self._cleared = False
                self._state = "failed"
            return result.raise_for_status() if raise_on_error else result


class OrchestrationWorkspaceStore:
    """Host-owned thread-safe in-memory store isolated by trusted scope."""

    def __init__(self, *, budget: WorkspaceBudget | None = None) -> None:
        self._budget = budget if budget is not None else DEFAULT_WORKSPACE_BUDGET
        if not isinstance(self._budget, WorkspaceBudget):
            raise TypeError("budget must be a WorkspaceBudget or None")
        self._lock = threading.RLock()
        self._scopes: dict[tuple[str, str, str, str, str, str], _ScopeBucket] = {}

    @property
    def budget(self) -> WorkspaceBudget:
        return self._budget

    def active_scope_count(self) -> int:
        with self._lock:
            return sum(1 for bucket in self._scopes.values() if bucket.entries)

    def scope_revision(self, scope: OrchestrationWorkspaceScope) -> int:
        trusted = _require_scope(scope)
        with self._lock:
            bucket = self._scopes.get(trusted.identity_tuple())
            return bucket.scope_revision if bucket is not None else 0

    def list_index(self, scope: OrchestrationWorkspaceScope) -> WorkspaceIndex:
        """Return metadata-only index for ``scope`` (never includes value bodies)."""

        trusted = _require_scope(scope)
        with self._lock:
            bucket = self._scopes.get(trusted.identity_tuple())
            if bucket is None:
                return WorkspaceIndex(
                    scope_key=trusted.scope_key(),
                    scope_revision=0,
                    entries=(),
                    total_bytes=0,
                    entry_count=0,
                    durable_across_restart=False,
                    has_uncommitted_changes=False,
                )
            entries = tuple(
                bucket.entries[k].to_index_entry()
                for k in sorted(bucket.entries)
            )
            total_bytes = sum(item.size_bytes for item in entries)
            return WorkspaceIndex(
                scope_key=trusted.scope_key(),
                scope_revision=bucket.scope_revision,
                entries=entries,
                total_bytes=total_bytes,
                entry_count=len(entries),
                durable_across_restart=False,
                has_uncommitted_changes=False,
            )

    def has(self, scope: OrchestrationWorkspaceScope, key: str) -> bool:
        trusted = _require_scope(scope)
        valid_key = _validate_key(key, budget=self._budget)
        with self._lock:
            bucket = self._scopes.get(trusted.identity_tuple())
            return bucket is not None and valid_key in bucket.entries

    def get(self, scope: OrchestrationWorkspaceScope, key: str, default: Any = None) -> Any:
        trusted = _require_scope(scope)
        valid_key = _validate_key(key, budget=self._budget)
        with self._lock:
            bucket = self._scopes.get(trusted.identity_tuple())
            if bucket is None or valid_key not in bucket.entries:
                return default
            return json.loads(bucket.entries[valid_key].serialized_json)

    def get_entry(self, scope: OrchestrationWorkspaceScope, key: str) -> WorkspaceEntry | None:
        trusted = _require_scope(scope)
        valid_key = _validate_key(key, budget=self._budget)
        with self._lock:
            bucket = self._scopes.get(trusted.identity_tuple())
            if bucket is None or valid_key not in bucket.entries:
                return None
            return bucket.entries[valid_key].to_entry()

    def set(
        self,
        scope: OrchestrationWorkspaceScope,
        key: str,
        value: Any,
        *,
        expected_revision: int | None = None,
    ) -> WorkspaceCommitResult:
        tx = self.begin_transaction(scope)
        try:
            tx.set(key, value, expected_revision=expected_revision)
            return tx.commit()
        except Exception:
            tx.discard()
            raise

    def delete(
        self,
        scope: OrchestrationWorkspaceScope,
        key: str,
        *,
        expected_revision: int | None = None,
    ) -> WorkspaceCommitResult:
        tx = self.begin_transaction(scope)
        try:
            tx.delete(key, expected_revision=expected_revision)
            return tx.commit()
        except Exception:
            tx.discard()
            raise

    def clear(self, scope: OrchestrationWorkspaceScope) -> WorkspaceCommitResult:
        tx = self.begin_transaction(scope)
        try:
            tx.clear()
            return tx.commit()
        except Exception:
            tx.discard()
            raise

    def begin_transaction(
        self,
        scope: OrchestrationWorkspaceScope,
        *,
        execution_id: str = "",
        cancel_requested: Callable[[], bool] | None = None,
    ) -> WorkspaceTransaction:
        """Snapshot ``scope`` and return an isolated write-set transaction."""

        trusted = _require_scope(scope)
        with self._lock:
            bucket = self._scopes.get(trusted.identity_tuple())
            if bucket is None:
                base_revision = 0
                snapshot: dict[str, _StoredEntry] = {}
            else:
                base_revision = bucket.scope_revision
                snapshot = dict(bucket.entries)
        return WorkspaceTransaction(
            store=self,
            scope=trusted,
            base_scope_revision=base_revision,
            snapshot=snapshot,
            execution_id=execution_id,
            cancel_requested=cancel_requested,
        )

    @contextmanager
    def transaction(
        self,
        scope: OrchestrationWorkspaceScope,
        *,
        execution_id: str = "",
        cancel_requested: Callable[[], bool] | None = None,
        auto_commit: bool = True,
    ) -> Iterator[WorkspaceTransaction]:
        """Context manager that discards on exception/cancellation and commits on clean exit."""

        tx = self.begin_transaction(
            scope,
            execution_id=execution_id,
            cancel_requested=cancel_requested,
        )
        try:
            yield tx
        except BaseException:
            tx.discard()
            raise
        if tx.is_active:
            if auto_commit:
                tx.commit(raise_on_error=True)
            else:
                tx.discard()

    def _commit_transaction(self, tx: WorkspaceTransaction) -> WorkspaceCommitResult:
        identity = tx.scope.identity_tuple()
        with self._lock:
            bucket = self._scopes.get(identity)
            current_rev = bucket.scope_revision if bucket is not None else 0
            last_clear_rev = bucket.last_clear_revision if bucket is not None else 0
            current_entries = bucket.entries if bucket is not None else {}

            # No-op check when nothing was mutated in this transaction.
            if not tx._cleared and not tx._pending_writes and not tx._pending_deletes:
                return WorkspaceCommitResult(
                    ok=True,
                    status="unchanged",
                    scope_revision=current_rev,
                )

            # A clear with an empty base and empty store and no writes is also a no-op.
            if (
                tx._cleared
                and not tx._pending_writes
                and not current_entries
                and current_rev == tx._base_scope_revision
            ):
                return WorkspaceCommitResult(
                    ok=True,
                    status="unchanged",
                    scope_revision=current_rev,
                )

            conflicts: list[WorkspaceConflict] = []
            if tx._cleared:
                if current_rev != tx._base_scope_revision:
                    conflicts.append(
                        WorkspaceConflict(
                            key="*",
                            expected_revision=tx._base_scope_revision,
                            actual_revision=current_rev,
                            reason="scope_changed_since_snapshot_before_clear",
                        )
                    )
            else:
                if last_clear_rev > tx._base_scope_revision:
                    conflicts.append(
                        WorkspaceConflict(
                            key="*",
                            expected_revision=tx._base_scope_revision,
                            actual_revision=last_clear_rev,
                            reason="scope_cleared_since_snapshot",
                        )
                    )
                touched_keys = sorted(set(tx._pending_writes) | tx._pending_deletes)
                for key in touched_keys:
                    snap_entry = tx._snapshot.get(key)
                    expected_rev = snap_entry.revision if snap_entry is not None else 0
                    actual_entry = current_entries.get(key)
                    actual_rev = actual_entry.revision if actual_entry is not None else 0
                    if actual_rev != expected_rev:
                        conflicts.append(
                            WorkspaceConflict(
                                key=key,
                                expected_revision=expected_rev,
                                actual_revision=actual_rev,
                                reason="concurrent_modification",
                            )
                        )

            if conflicts:
                conflict_tuple = tuple(conflicts)
                keys_desc = ", ".join(c.key for c in conflict_tuple)
                return WorkspaceCommitResult(
                    ok=False,
                    status="conflict",
                    scope_revision=current_rev,
                    conflicts=conflict_tuple,
                    error_code="workspace_conflict",
                    error_message=(
                        f"Concurrent workspace modification detected on [{keys_desc}]; "
                        "transaction rejected without overwriting committed state."
                    ),
                )

            # Build candidate next state and validate budgets before publishing.
            next_revision = current_rev + 1
            candidate_entries = {} if tx._cleared else dict(current_entries)
            deleted_keys: list[str] = []
            if tx._cleared:
                deleted_keys.extend(sorted(k for k in current_entries if k not in tx._pending_writes))
            for key in sorted(tx._pending_deletes):
                if key in candidate_entries:
                    candidate_entries.pop(key, None)
                    deleted_keys.append(key)

            committed_keys = sorted(tx._pending_writes)
            for key in committed_keys:
                pending = tx._pending_writes[key]
                candidate_entries[key] = _StoredEntry(
                    name=pending.name,
                    value_type=pending.value_type,
                    size_bytes=pending.size_bytes,
                    revision=next_revision,
                    serialized_json=pending.serialized_json,
                )

            try:
                _check_budget_for_entries(candidate_entries, self._budget)
            except WorkspaceBudgetExceededError as exc:
                return WorkspaceCommitResult(
                    ok=False,
                    status="budget_exceeded",
                    scope_revision=current_rev,
                    error_code=exc.code,
                    error_message=exc.message,
                )

            # Publish atomically.
            if bucket is None:
                bucket = _ScopeBucket()
                self._scopes[identity] = bucket
            bucket.entries = candidate_entries
            bucket.scope_revision = next_revision
            if tx._cleared:
                bucket.last_clear_revision = next_revision

            return WorkspaceCommitResult(
                ok=True,
                status="committed",
                scope_revision=next_revision,
                committed_keys=tuple(committed_keys),
                deleted_keys=tuple(sorted(set(deleted_keys))),
                cleared=tx._cleared,
            )
