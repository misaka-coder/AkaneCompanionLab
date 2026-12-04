import type { InjectionKey } from 'vue';
import type { MessageView } from '../app/models';

export type ForkAfter = (message: MessageView) => Promise<boolean>;
export const forkAfterKey: InjectionKey<ForkAfter> = Symbol('workbench.forkAfter');

const reasons: Record<string,string> = {
  branch_checkpoint_unavailable:'此节点没有可用的分支记录，无法从这里另开对话。',
  branch_completed_turn_required:'当前回合还在运行，请停止后重试。',
  branch_human_turn_boundary_required:'此输入暂时无法重新开始。',
  branch_persisted_input_unavailable:'尚未读取到这条输入的持久记录，请稍后重试。',
  branch_prefix_not_settled:'此前还有未结束的任务，请稍后重试。',
  branch_source_still_stopping:'原任务正在停止，请稍后重试。',
  branch_memory_kernel_upgrade_required:'记忆内核需要更新后才能创建分支。',
};
export function branchError(error: unknown) {
  const reason = error instanceof Error ? error.message : String(error);
  return reasons[reason] || reason;
}
