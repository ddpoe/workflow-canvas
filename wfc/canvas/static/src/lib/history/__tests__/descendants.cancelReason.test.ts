/**
 * A cancelled run's Descendants card says why that run was cancelled.
 *
 * The card's meta line reads the one source of these sentences
 * (`cancelReasonText`), as History's rows, the run panel and the Inspector
 * do. Component test over the real view and stores.
 */
import { describe, it, expect, afterEach, beforeEach } from 'vitest';
import { render, cleanup } from '@testing-library/svelte';
import DescendantsView from '../DescendantsView.svelte';
import { runs, resetFilters, descendantsCollapsed, selectedRunId } from '../historyStore';
import { cancelReasonText } from '../historyUtils';
import type { WfcRun } from '../historyApi';

function cancelled(cancelReason: string | null): WfcRun {
  return {
    id: 'gone', module: 'seg', method: 'normalize', version: 3, timestamp: 0, duration: null,
    status: 'cancelled', inputs: {}, outputs: {}, outputAvailability: {}, metrics: {},
    dataSource: 'sample_a', parentRunIds: [], upstreamRunIds: [], parents: [],
    experimentId: 'e', runName: 'pip/run', nid: 'v1', user: 'u', favorite: false,
    pipelineId: null, scriptPath: null, cancelReason,
  } as unknown as WfcRun;
}

/** The meta line of the one card the view draws for `run`. */
function cardLine(run: WfcRun): string {
  runs.set([run]);
  const { container } = render(DescendantsView);
  const line = container.querySelector('.tree-card .card-line2');
  expect(line).not.toBeNull();
  return line!.textContent!.replace(/\s+/g, ' ').trim();
}

beforeEach(() => {
  runs.set([]);
  resetFilters();
  descendantsCollapsed.set(new Set());
  selectedRunId.set(null);
});

afterEach(() => cleanup());

describe('a cancelled Descendants card', () => {
  it.each([
    ['user', 'cancelled — Stopped by you'],
    ['upstream_failed', 'cancelled — Upstream step failed'],
    ['not_run', 'cancelled — Not run: the pipeline ended before it started'],
    ['interrupted', 'cancelled — Interrupted: the server stopped before it started'],
    ['engine_failed', 'cancelled — Not run: the engine failed'],
  ])('says why a run cancelled for %s was cancelled', (reason, line) => {
    const run = cancelled(reason);
    expect(cardLine(run)).toBe(line);
    // The words are the one source's, not the card's own.
    expect(line).toBe(`cancelled — ${cancelReasonText(run).text}`);
  });

  it('gives a reason it does not know as the server sent it', () => {
    const run = cancelled('quota_exceeded');
    expect(cardLine(run)).toBe('Cancelled: quota_exceeded');
    expect(cancelReasonText(run).text).toBe('Cancelled: quota_exceeded');
  });

  it('reads Cancelled for a run with no recorded reason', () => {
    expect(cardLine(cancelled(null))).toBe('Cancelled');
  });

  it('a run stopped by the user does not read as an upstream failure', () => {
    expect(cardLine(cancelled('user'))).not.toMatch(/upstream/i);
  });
});
