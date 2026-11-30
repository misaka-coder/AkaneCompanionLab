import type { SessionView } from '../app/models';

export interface SessionGroup {
  key: string;
  name: string;
  directory?: string;
  sessions: SessionView[];
}

/** Stable identities, never display names: two projects can share a title. */
export function sessionProjectGroup(session: SessionView): Omit<SessionGroup, 'sessions'> {
  const project = session.projectSummary ?? session.project;
  if (!project) return { key: 'unknown', name: '项目待确认' };
  if (project.project_id) return {
    key: `project:${project.project_id}`,
    name: project.name || '已绑定项目', directory: project.working_directory,
  };
  if (!project.available) return { key: 'unknown', name: '项目待确认' };
  if (project.bound === false) return { key: 'unbound', name: '未绑定项目' };
  if (project.working_directory) return {
    key: `directory:${project.working_directory}`,
    name: project.name || project.working_directory, directory: project.working_directory,
  };
  return { key: 'unknown', name: '项目待确认' };
}

function groupOrderRank(key: string): number {
  if (key === 'unknown') return 2;
  if (key === 'unbound') return 1;
  return 0;
}

/** Default collapsed sidebar groups: legacy unverified sessions stay tucked away unless selected or searched. */
export function initialCollapsedGroups(): Set<string> {
  return new Set(['unknown']);
}

/** Preserve server order within each tier/group; real projects precede unbound/unknown; role conversations stay separate. */
export function groupSessions(sessions: SessionView[]) {
  const characters: SessionView[] = [];
  const groups = new Map<string, SessionGroup>();
  for (const session of sessions) {
    if (session.kind === 'character') { characters.push(session); continue; }
    const identity = sessionProjectGroup(session);
    let group = groups.get(identity.key);
    if (!group) { group = { ...identity, sessions: [] }; groups.set(identity.key, group); }
    group.sessions.push(session);
  }
  const ordered = [...groups.values()].sort((a, b) => groupOrderRank(a.key) - groupOrderRank(b.key));
  return { characters, groups: ordered };
}

export function groupIsOpen(key: string, collapsed: ReadonlySet<string>, query: string): boolean {
  // The caller already filtered sessions: all matching rows must remain reachable.
  return Boolean(query.trim()) || !collapsed.has(key);
}

function compactPreview(raw: string): string {
  return raw
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/^\s{0,3}(?:#{1,6}\s+|>\s+|[-*+]\s+)/gm, '')
    .replace(/(\*\*|__|\*|`|\[|\])/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function shortIdSuffix(id: string): string {
  const clean = id.replace(/^subagent_/, '').trim();
  return clean.length > 5 ? clean.slice(-5) : clean;
}

/**
 * Informative secondary line inside a project group: avoids repeating the group
 * heading and prefers real backend summary/model hints so same-named sessions
 * remain distinguishable at a glance.
 */
export function sessionSubtitle(session: SessionView, siblings: readonly SessionView[] = []): string {
  const project = session.projectSummary ?? session.project;
  const duplicateName = siblings.filter(item => item.name === session.name).length > 1;
  const parts: string[] = [];

  if (project?.error) parts.push('项目不可用');
  else if (project?.pending) parts.push('项目切换下次生效');

  const summary = compactPreview(session.summary ?? '');
  if (summary) parts.push(summary);
  else if (session.model) parts.push(session.model);
  else if (session.branch) parts.push('分支会话');

  if (duplicateName && !summary) {
    const suffix = shortIdSuffix(session.id);
    if (suffix) parts.push(`#${suffix}`);
  }

  return parts.length ? parts.join(' · ') : '工作会话';
}
