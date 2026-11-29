/**
 * Shared utility functions for the History tab components.
 */
import type { CancelReason, WfcRun } from './historyApi.js';
import { COLLAPSED_SAMPLE, type ModuleDef } from '../shared/types.js';

/**
 * Format a Unix-epoch millisecond timestamp into a human-readable string.
 *
 * Returns short date + time, e.g. "Apr 9, 2026 02:30 PM".
 */
export function formatTimestamp(ms: number): string {
  if (!ms) return '--';
  const d = new Date(ms);
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
    + ' ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}

/**
 * Format a duration in seconds into a human-readable string.
 *
 * Returns e.g. "12.3s" or "2m 15s".
 */
export function formatDuration(seconds: number | null): string {
  if (!seconds) return '--';
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const mins = Math.floor(seconds / 60);
  const secs = Math.round(seconds % 60);
  return `${mins}m ${secs}s`;
}

/**
 * Format a byte count as a short human-readable string.
 * Returns e.g. "812 B", "1.4 KB", "23.7 MB".
 */
export function formatBytes(bytes: number): string {
  if (bytes == null || Number.isNaN(bytes)) return '--';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

/**
 * Format a timestamp as a compact relative time: "just now", "3m ago",
 * "2h ago", "4d ago", else the short date.
 *
 * Takes epoch milliseconds, as the History views hold them, or an ISO date
 * string, as the Inspector's panels hold them. A string nothing can parse
 * gives NaN and falls into the same "--" as a missing timestamp, rather
 * than printing the result of arithmetic on it.
 */
export function formatRelativeTime(when: number | string): string {
  const ms = typeof when === 'number' ? when : Date.parse(when);
  if (!ms) return '--';
  const delta = Date.now() - ms;
  if (delta < 0) return 'just now';
  const sec = Math.floor(delta / 1000);
  if (sec < 60) return 'just now';
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr}h ago`;
  const day = Math.floor(hr / 24);
  if (day < 7) return `${day}d ago`;
  return new Date(ms).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

/**
 * Map a run status string to a CSS color variable.
 */
export function statusColor(status: string): string {
  switch (status) {
    case 'success': return 'var(--status-ok)';
    case 'failed': return 'var(--status-failed)';
    case 'running': return 'var(--status-active)';
    case 'cancelled': return 'var(--status-cancelled)';
    default: return 'var(--text-muted, #666)';
  }
}

/** The kinds of status pill the Pipelines view draws. */
export type PillKind =
  | 'succeeded' | 'cached' | 'failed' | 'cancelled' | 'running' | 'mixed' | 'unknown';

/** Each pill's text (the pill's CSS writes it upper case). */
export const PILL_LABEL: Record<PillKind, string> = {
  succeeded: '● Succeeded',
  cached: '⟳ Cached',
  failed: '● Failed',
  cancelled: '● Cancelled',
  running: 'Running',
  mixed: '◐ Mixed',
  unknown: '—',
};

/** The pill a run shows: a cache hit is CACHED, any other success SUCCEEDED. */
export function runPillKind(run: Pick<WfcRun, 'status' | 'cacheSourceRunId'>): PillKind {
  switch (run.status) {
    case 'success': return run.cacheSourceRunId ? 'cached' : 'succeeded';
    case 'failed': return 'failed';
    case 'cancelled': return 'cancelled';
    case 'running':
    case 'pending': return 'running';
    default: return 'unknown';
  }
}

/** The pill a pipeline shows for the status the server's summary gives it. */
export function pipelinePillKind(status: string | null): PillKind {
  switch (status) {
    case 'succeeded':
    case 'failed':
    case 'cancelled':
    case 'running':
    case 'mixed':
      return status;
    default: return 'unknown';
  }
}

/** Why a cancelled run was cancelled, in words, and the failed run it names. */
export interface CancelReasonText {
  text: string;
  /** For an upstream failure: the failed run, its step and its sample. */
  cause: { runId: string; method: string | null; sample: string | null } | null;
}

/**
 * The recorded cancel reasons `cancelReasonText` has words of its own for:
 * every member of `CancelReason`, which the compiler requires here, so a
 * reason added to the type cannot be left out.
 */
const KNOWN_CANCEL_REASONS: Readonly<Record<CancelReason, true>> = {
  user: true, not_run: true, interrupted: true, engine_failed: true, upstream_failed: true,
};

/** Whether a recorded cancel reason is one `cancelReasonText` has words for. */
export function isKnownCancelReason(reason: string | null | undefined): boolean {
  return reason != null && Object.hasOwn(KNOWN_CANCEL_REASONS, reason);
}

/**
 * Say why a cancelled run was cancelled, from its recorded reason. An
 * upstream failure names the failed run's step and sample, and carries its
 * run id apart, for a link shown after them; a failed run whose step the
 * payload does not name (no longer in the table) gets no link, since a run
 * id is never shown on its own. A collapsed run's sample reads "all samples".
 * A reason outside the five known ones is given as the server sent it, after
 * "Cancelled"; a run with no recorded reason reads "Cancelled".
 *
 * This is the one source of these sentences: History's rows and run panel
 * and the Inspector's banner all read it.
 */
export function cancelReasonText(
  run: Pick<WfcRun, 'cancelledDueToRunId' | 'cancelledDueToMethod' | 'cancelledDueToSample'>
    & { cancelReason?: string | null },
): CancelReasonText {
  if (run.cancelReason === 'user') return { text: 'Stopped by you', cause: null };
  if (run.cancelReason === 'not_run') {
    return { text: 'Not run: the pipeline ended before it started', cause: null };
  }
  if (run.cancelReason === 'interrupted') {
    return { text: 'Interrupted: the server stopped before it started', cause: null };
  }
  if (run.cancelReason === 'engine_failed') {
    return { text: 'Not run: the engine failed', cause: null };
  }
  if (run.cancelReason === 'upstream_failed') {
    const sample = run.cancelledDueToSample === COLLAPSED_SAMPLE
      ? 'all samples' : run.cancelledDueToSample ?? null;
    const cause = run.cancelledDueToRunId && run.cancelledDueToMethod
      ? { runId: run.cancelledDueToRunId, method: run.cancelledDueToMethod, sample }
      : null;
    return { text: 'Upstream step failed', cause };
  }
  return { text: run.cancelReason ? `Cancelled: ${run.cancelReason}` : 'Cancelled', cause: null };
}

/**
 * Whether a run ran its method's newest registered version, by the
 * builder's modules list. False when the run records no version or the
 * list does not hold its method.
 */
export function ranNewestVersion(
  run: Pick<WfcRun, 'module' | 'method' | 'versionIdentity'>,
  modules: ModuleDef[],
): boolean {
  if (!run.versionIdentity) return false;
  const method = modules.find(m => m.name === run.module)
    ?.methods.find(m => m.name === run.method);
  return method?.versions?.find(v => v.newest)?.identity === run.versionIdentity;
}

/**
 * Format run inputs/params as a compact key=value string.
 *
 * Returns at most `max` key=value pairs, joined by ", ".
 * Long values are truncated.
 */
export function formatParams(inputs: Record<string, unknown>, max: number = 2): string {
  const entries = Object.entries(inputs || {});
  if (entries.length === 0) return '';
  return entries.slice(0, max).map(([k, v]) => {
    const vs = typeof v === 'object' ? JSON.stringify(v) : String(v);
    const truncated = vs.length > 20 ? vs.slice(0, 17) + '...' : vs;
    return `${k}=${truncated}`;
  }).join(', ');
}
