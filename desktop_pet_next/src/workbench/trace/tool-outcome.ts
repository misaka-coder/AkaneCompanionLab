import { statusLabel, type ToolView } from '../app/models';

// These are structured pre-commit rejection reasons from the workspace writer,
// not matches against stdout, argument text or a human-readable error message.
const preconditions: Record<string, readonly string[]> = {
  apply_patch: ['hunk_not_applicable', 'source_missing', 'path_conflict', 'base_hash_mismatch'],
  edit: ['old_string_not_found', 'old_string_not_unique', 'source_missing', 'base_hash_mismatch'],
  write_file: ['source_missing', 'path_conflict', 'base_hash_mismatch'],
};
export function isUnchangedReceipt(name: string, data: Record<string, any>) {
  return data.output_source === 'capability_result' && ['failed', 'rejected'].includes(data.status)
    && Object.hasOwn(preconditions, name) && preconditions[name].includes(data.reason);
}

export const toolStatusLabel = { ...statusLabel, unchanged: '文件未修改', process_exit: '进程已退出' };
export function shownToolStatus(tool: ToolView): ToolView['status'] {
  // A process poll cannot repair a failed invocation. Conversely a real child
  // process exit is an observed outcome, not a failed tool call.
  if (tool.status === 'failed') return 'failed';
  if (tool.processStatus === 'failed' && tool.process && typeof tool.processExitCode === 'number' && tool.processExitCode !== 0)
    return 'process_exit';
  return tool.processStatus || tool.status;
}
