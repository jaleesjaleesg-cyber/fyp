import type {AgentRunRecord, ResponsibilitiesOverview} from './generated/contracts';

export const RESPONSIBILITY_STATE_LABEL: Record<string, string> = {
  draft: 'Draft (inactive)',
  active: 'Running',
  waiting: 'Waiting for trigger',
  paused: 'Paused',
  needs_input: 'Needs owner input',
  completed: 'Completed',
  stopped: 'Stopped',
  failed: 'Failed',
};

export function responsibilityStateLabel(state: string): string {
  return RESPONSIBILITY_STATE_LABEL[state] ?? state;
}

export function isExternalSlashCommand(text: string): boolean {
  const s = text.trim();
  return s === '/mode local' || s.startsWith('/mode local ') || s === '/external' || s.startsWith('/external ');
}

export function isAgentSlashCommand(text: string): boolean {
  const s = text.trim();
  return s === '/stop all' || s.startsWith('/stop all ') || s === '/agent' || s.startsWith('/agent ');
}

export function isSlashCommand(text: string): boolean {
  const s = text.trim();
  const isWorker = s === '/worker' || s.startsWith('/worker ') || s === '/remote' || s.startsWith('/remote ');
  return isExternalSlashCommand(text) || isAgentSlashCommand(text) || isWorker;
}

export function groupRunsByParent<T extends Pick<AgentRunRecord, 'run_id' | 'parent_run_id'>>(
  runs: readonly T[],
): {topRuns: T[]; childrenByParent: Map<string, T[]>} {
  const topRuns: T[] = [];
  const childrenByParent = new Map<string, T[]>();
  for (const r of runs) {
    if (r.parent_run_id) {
      const arr = childrenByParent.get(r.parent_run_id) ?? [];
      arr.push(r);
      childrenByParent.set(r.parent_run_id, arr);
    } else {
      topRuns.push(r);
    }
  }
  return {topRuns, childrenByParent};
}

export function formatAgentNavBadge(
  overview: Pick<ResponsibilitiesOverview, 'unread_notifications' | 'responsibilities'> & {
    service: Pick<ResponsibilitiesOverview['service'], 'active_responsibilities' | 'waiting_responsibilities'>;
  },
): string {
  const liveCount = overview.service.active_responsibilities + overview.service.waiting_responsibilities;
  if (overview.unread_notifications > 0) return `${overview.unread_notifications} new`;
  if (liveCount > 0) return `${liveCount} on`;
  if (overview.responsibilities.length > 0) return String(overview.responsibilities.length);
  return '—';
}

export function intersectAllowedTools(parentTools: readonly string[], requestedTools: readonly string[]): string[] {
  const allowed = new Set(parentTools);
  return Array.from(new Set(requestedTools.filter(name => allowed.has(name))));
}
