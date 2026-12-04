/** Display models. These are not Agent identities or a second task ledger. */
export type RunStatus =
  | "idle"
  | "running"
  | "completed"
  | "failed"
  | "stopped"
  | "queued"
  | "paused"
  | "unknown"
  | "approval";

export interface SessionView {
  id: string;
  name: string;
  speaker: string;
  kind: "character" | "agent";
  status: RunStatus;
  archived: boolean;
  model: string;
  summary?: string;
  runId?: string;
  executionEpoch?: number;
  stateRevision?: number | string;
  snapshotReady?: boolean;
  recovery?: RecoveryView;
  maintenance?: MaintenanceView;
  controlBusy?: boolean;
  controlError?: string;
  usage?: UsageView;
  project?: ProjectContext;
  /** Lightweight catalog/binding metadata, not filesystem availability or a run snapshot. */
  projectSummary?: SessionProjectSummary;
  branch?: { branch_id: string; source_agent_id: string; event_id: string; mode: string; status: string; prefix_history_available?: boolean;
    goal_copy?: { status: 'copied_paused' | 'copied_terminal' | 'none' | 'unavailable'; source_goal_id?: string; source_revision?: number; goal_id?: string } };
}

export interface RecoveryView {
  stage?: string;
  last_failure?: { kind?: string; message?: string; [key: string]: unknown } | null;
  actual_attempts?: number | null;
  next_retry_at?: number | null;
  stoppable?: boolean;
  continuable?: boolean;
  continue_block_reason?: string;
  reason?: string;
}

export interface MaintenanceView {
  available?: boolean;
  state?: string;
  revision?: number | string;
  operation_id?: string;
  last_reason?: string;
  actual_attempts?: number;
  next_attempt_at?: number | null;
  history_preserved?: boolean;
  committed?: boolean;
}

export interface GoalView {
  goal_id: string;
  revision: number;
  objective: string;
  completion_criteria: string;
  progress: string;
  next_step: string;
  blocker: string;
  checklist: { text: string; done: boolean }[] | null;
  status: "active" | "paused" | "blocked" | "complete" | "cancelled";
}
export interface QuestionView {
  question_id: string;
  revision: number;
  status: "pending" | "answered" | "withdrawn" | "closed";
  prompt: string;
  kind: "single" | "multiple" | "text";
  options: { option_id: string; label: string }[];
  allow_custom: boolean;
  goal_id?: string;
  answer?: { answer_id: string; question_revision: number; selected: string[]; custom: string;
    delivery_status: "pending" | "accepted" | "failed" | "unknown";
    delivery_receipt?: { reason?: string; status?: string } } | null;
}

export function questionNeedsAttention(question: QuestionView): boolean {
  return question.status === "pending" || (question.status === "answered" &&
    !!question.answer && question.answer.delivery_status !== "accepted");
}

export interface ProjectContext {
  available: boolean;
  project_id?: string;
  name?: string;
  working_directory?: string;
  running_directory?: string | null;
  bound?: boolean;
  pending?: boolean;
  error?: string;
}
export type SessionProjectSummary = Pick<ProjectContext,
  "available" | "project_id" | "name" | "working_directory" | "bound" | "pending" | "error">;
export interface ProjectOption { workspace_id: string; display_name: string; available: boolean; state: string }
export interface ProjectChoice { project_id?: string; path?: string }

export interface UsageView {
  requests: number;
  input_reported: number;
  output_reported: number;
  cache_reported: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cached_tokens: number | null;
  cache_input_tokens: number | null;
  cache_ratio: number | null;
}

export interface ToolView {
  id: string;
  name: string;
  target: string;
  status: RunStatus | 'unchanged' | 'process_exit';
  failureReason?: string;
  duration?: string;
  startedAt?: number;
  timing?: { admission_ms?: number; business_execution_ms?: number; foreground_wait_ms?: number };
  input: Record<string, unknown>;
  output: string;
  exitCode?: number;
  resourceId?: string;
  inputSequence?: number;
  resultSequence?: number;
  inputText?: string;
  outputTotal?: number;
  outputLoaded?: boolean;
  outputOffset?: number | null;
  error?: string;
  process?: boolean;
  cursor?: string;
  processStatus?: RunStatus;
  processOutput?: string;
  processExitCode?: number;
  processReason?: string;
  processError?: string;
  processProgress?: { elapsed_seconds?: number; output_bytes?: number; output_idle_seconds?: number };
}

export interface RequestedMemoryRef {
  memory_id: string;
  conversation: string;
  title?: string;
  period_label?: string;
  node_type?: "episodic" | "semantic";
}

export interface MessageView {
  id: string;
  role: "user" | "assistant" | "event";
  speaker: string;
  time: string;
  text: string;
  inputKind?: string;
  questionId?: string;
  questionPrompt?: string;
  requestedSkills?: string[];
  requestedMemories?: RequestedMemoryRef[];
  branchable?: boolean;
  /** Only exposed for a server-attested inclusive checkpoint. A merged final's
   * display id may refer to the start of the stage, not the event to fork. */
  forkAfterId?: string;
  tools?: ToolView[];
  resources?: string[];
  sequence?: number;
  textTotal?: number;
  textOffset?: number | null;
  textLoading?: boolean;
  textError?: string;
  runId?: string;
  requestId?: string;
  /** Explicit final delivery, not a guess based on the last model request. */
  isFinal?: boolean;
  /** Observed turn outcome only; does not assert that the durable job/background work ended. */
  turnStatus?: RunStatus;
  phase?: "waiting" | "thinking" | "streaming" | "completed" | "failed" | "stopped" | "inactive";
  /** Display-only reveal of `text` while a run is live; copy always uses `text`. */
  streamText?: string;
  streamReasoning?: string;
  startedAt?: number;
  failureKind?: "read_timeout" | "stream_interrupted";
  runStartedAt?: number;
  runEndedAt?: number;
  reasoning?: string;
  streamed?: boolean;
  model?: string;
  timing?: { elapsed_ms: number; first_response_ms: number | null; first_reasoning_ms: number | null; first_text_ms: number | null };
  usage?: { input_tokens: number | null; output_tokens: number | null; cached_tokens: number | null; reasoning_tokens: number | null };
  edit?: { path: string; operation: string; previewUnavailable?: string; truncated: boolean; addedLines?: number; removedLines?: number };
}

export interface ResourceView {
  id: string;
  name: string;
  path: string;
  kind: "image" | "markdown" | "code" | "html" | "diff" | "audio" | "video" | "pdf" | "csv" | "unknown";
  mimeType?: string;
  tableRows?: string[][];
  pdfBlob?: Blob;
  description: string;
  content: string;
  url?: string;
  /** Event-name/MIME hint only; preview still requires authenticated metadata and byte verification. */
  imageCandidate?: boolean;
  loaded?: boolean;
  error?: string;
  truncated?: boolean;
  itemType?: string;
  diffSections?: { label: string; text: string }[];
}

export interface WorkbenchData {
  sessions: SessionView[];
  messages: Record<string, MessageView[]>;
  resources: Record<string, ResourceView[]>;
}

export const statusLabel: Record<RunStatus, string> = {
  idle: "待命",
  running: "正在执行",
  completed: "已完成",
  failed: "执行失败",
  stopped: "已停止",
  queued: "已排队",
  paused: "已暂停",
  unknown: "状态未知",
  approval: "等待审批",
};
