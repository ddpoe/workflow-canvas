/**
 * Open in Canvas and Watch in Canvas reattach through one function
 * (`openPipeline.ts::reattachPipeline`): after the load, the status is read
 * once; a running pipeline is attached, an ended one restored, and the
 * document is kept on its own, saying why, when the last run does not match
 * it, or (Open only) cannot be read. The canvas's pipeline id ends as the
 * opened pipeline's in every branch, unless a run started meanwhile.
 *
 * Drives the real stores, the real load and the real pipeline machine
 * singleton; only `fetch` and the pipeline-document route are stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import type { PipelineJSON, RunStatus } from '../../shared/types';
import type { BackendNodeState } from '../../machines/services';
import { NO_REMOTE_PUSH } from '../../__fixtures__/timelines';

const fetchPipelineDocument = vi.fn(async (_id: string): Promise<PipelineJSON> => DOC);

vi.mock('../historyApi.js', async importOriginal => ({
  ...(await importOriginal<typeof import('../historyApi.js')>()),
  fetchPipelineDocument: (id: string) => fetchPipelineDocument(id),
}));

import { openPipelineInCanvas, statusMatchesDocument } from '../openPipeline';
import { STATUS_READ_TIMEOUT_MS } from '../historyApi';
import { watchPipelineInCanvas } from '../watchPipeline';
import {
  dispatchReset, dispatchRestore, dispatchRun, jobIdMirrorSettled, pipelineRunActor,
} from '../../machines/root';
import { clearRunState, flashToast, nodes, pipelineName, runState, updateNodeData } from '../../builder/stores';
import { canvasPipelineId } from '../../builder/pipeline';
import { pushState } from '../../builder/undo';
import { confirmDialogState } from '../../shared/uiState';

/** An Input Selector feeding two method steps. */
const DOC: PipelineJSON = {
  name: 'P',
  nodes: [
    { id: 'sel', type: 'input_selector', method: '', params: {}, samples: ['s1'] },
    { id: 'a', type: 'method', method: 'filter', module: 'mod', params: {} },
    { id: 'b', type: 'method', method: 'plot', module: 'mod', params: {} },
  ],
  links: [],
  samples: ['s1'],
};

const row = (s: Partial<BackendNodeState>) => ({ ...NO_REMOTE_PUSH, status: 'pending', ...s });

/** The status of P after it ended: a ran, b failed. */
const ENDED = {
  job_id: 'pipe-1',
  log: '',
  overall_status: 'failed',
  thread_alive: false,
  node_states: {
    a: row({ status: 'completed', run_ids: ['r-a'], tally: { running: 0, completed: 1, failed: 0 } }),
    b: row({ status: 'failed', run_ids: ['r-b'], error: 'boom', error_run_id: 'r-b' }),
  },
};

/** The status of P while it runs: nothing has started yet. */
const RUNNING = {
  ...ENDED,
  overall_status: 'running',
  thread_alive: true,
  node_states: { a: row({}), b: row({}) },
};

/**
 * What the status route answers: a body, a 404, a 500, a body that is not
 * JSON, a failed request, nothing at all (`hang`), or headers whose body
 * never arrives (`body hang`).
 */
let answer: unknown;
/** When set, the status route answers only once it settles. */
let statusGate: Promise<void> | null;
/** Called as the status route is asked. */
let onStatusAsked: () => void;

/** A promise and the function that settles it. */
function deferred(): { promise: Promise<void>; settle: () => void } {
  let settle!: () => void;
  const promise = new Promise<void>(r => { settle = r; });
  return { promise, settle };
}

beforeEach(() => {
  answer = ENDED;
  statusGate = null;
  onStatusAsked = () => {};
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).startsWith('/api/workflow/status/')) {
      onStatusAsked();
      if (statusGate) await statusGate;
      if (answer === 'hang') return new Promise(() => {});
      if (answer === 'body hang') return { ok: true, status: 200, json: () => new Promise(() => {}) };
      if (answer === 404) return { ok: false, status: 404, json: async () => ({}) };
      if (answer === 500) return { ok: false, status: 500, json: async () => ({ detail: 'boom' }) };
      if (answer === 'not json') {
        return { ok: true, status: 200, json: async () => { throw new SyntaxError('Unexpected token'); } };
      }
      if (answer === 'reject') throw new TypeError('Failed to fetch');
      return { ok: true, status: 200, json: async () => answer };
    }
    // Anything else (validate, run) never answers: a submit stays in flight.
    return new Promise(() => {});
  }));
  vi.stubGlobal('EventSource', class {
    onmessage = null;
    onerror = null;
    onopen = null;
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });
  fetchPipelineDocument.mockClear();
  confirmDialogState.set(null);
  flashToast.set(null);
  nodes.set([]);
  pipelineName.set('');
  canvasPipelineId.set(null);
});

afterEach(async () => {
  dispatchReset();
  await jobIdMirrorSettled();
  await new Promise(r => setTimeout(r, 0));
  vi.unstubAllGlobals();
});

/** Each method node's mark, by node id. */
function marks(): Record<string, RunStatus | undefined> {
  return Object.fromEntries(
    get(nodes).filter(n => n.id !== 'sel').map(n => [n.id, n.data.runStatus]),
  );
}

describe('Open in Canvas reads the status once after the load', () => {
  it('restores an ended pipeline: each node shows how it ended, the toolbar never reads running', async () => {
    const seen: boolean[] = [];
    const unsub = runState.subscribe(rs => seen.push(rs.running));

    expect(await openPipelineInCanvas('pipe-1', 'P')).toBe(true);
    unsub();

    const snap = pipelineRunActor.getSnapshot();
    expect(snap.value).toBe('done');
    expect(snap.context.jobId).toBe('pipe-1');
    expect(marks()).toEqual({ a: 'completed', b: 'failed' });
    expect(seen).not.toContain(true);
    expect(get(canvasPipelineId)).toBe('pipe-1');
    expect(get(flashToast)).toMatchObject({ kind: 'success', message: 'Loaded P into canvas with its last run' });
  });

  it('attaches to a pipeline still running, as Watch does', async () => {
    answer = RUNNING;

    expect(await openPipelineInCanvas('pipe-1', 'P')).toBe(true);

    const snap = pipelineRunActor.getSnapshot();
    expect(snap.value).toBe('polling');
    expect(snap.context.jobId).toBe('pipe-1');
    expect(marks()).toEqual({ a: 'pending', b: 'pending' });
    expect(get(runState)).toMatchObject({ running: true, jobId: 'pipe-1' });
    expect(get(canvasPipelineId)).toBe('pipe-1');
    expect(get(flashToast)).toMatchObject({ kind: 'success', message: 'Watching P in canvas' });
  });

  it.each([
    ['the server has no record of it', 404],
    ['the server did not answer', 'reject'],
    ['the server did not answer', 500],
    ['the server did not answer', 'not json'],
    ['the server did not answer', null],
    ['the server did not answer', { ...ENDED, thread_alive: undefined }],
    ['the server did not answer', { ...ENDED, node_states: null }],
    ['its steps do not match this document', {
      ...ENDED, node_states: { ...ENDED.node_states, z: row({ status: 'completed' }) },
    }],
    ['its steps do not match this document', {
      ...ENDED, node_states: { a: ENDED.node_states.a },
    }],
  ])('keeps the document only when %s (%#)', async (reason, status) => {
    answer = status;

    expect(await openPipelineInCanvas('pipe-1', 'P')).toBe(true);

    expect(get(nodes).map(n => n.id)).toEqual(['sel', 'a', 'b']);
    const snap = pipelineRunActor.getSnapshot();
    expect(snap.value).toBe('idle');
    expect(snap.context.nodeRefs).toEqual({});
    expect(marks()).toEqual({ a: 'idle', b: 'idle' });
    expect(get(canvasPipelineId)).toBe('pipe-1');
    expect(get(flashToast)).toMatchObject({
      kind: 'info',
      message: `Loaded P into canvas; its last run could not be read: ${reason}`,
    });
  });

  it.each([
    ['no answer at all', 'hang'],
    ['an answer whose body never arrives', 'body hang'],
  ])('counts a status read still unfinished after 10 s as no answer (%s)', async (_what, status) => {
    answer = status;
    const asked = deferred();
    onStatusAsked = asked.settle;
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    let settled = false;
    let opening!: Promise<boolean>;
    try {
      opening = openPipelineInCanvas('pipe-1', 'P').then(v => { settled = true; return v; });
      await asked.promise;
      await vi.advanceTimersByTimeAsync(STATUS_READ_TIMEOUT_MS - 1);
      expect(settled).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
    } finally {
      vi.useRealTimers();
    }

    expect(await opening).toBe(true);
    expect(pipelineRunActor.getSnapshot().value).toBe('idle');
    expect(get(canvasPipelineId)).toBe('pipe-1');
    expect(get(flashToast)).toMatchObject({
      kind: 'info',
      message: 'Loaded P into canvas; its last run could not be read: the server did not answer',
    });
  });

  it.each([['ended', ENDED], ['still running', RUNNING]])(
    'leaves a run started while the status was read alone (%s)',
    async (_what, status) => {
      answer = status;
      const gate = deferred();
      statusGate = gate.promise;
      const asked = deferred();
      onStatusAsked = asked.settle;

      const opening = openPipelineInCanvas('pipe-1', 'P');
      await asked.promise;
      dispatchRun({ nodes: DOC.nodes.map(n => ({ id: n.id, type: n.type })) });
      await vi.waitFor(() => {
        expect(pipelineRunActor.getSnapshot().value).toBe('submitting');
      });
      gate.settle();
      expect(await opening).toBe(true);
      await jobIdMirrorSettled();

      const snap = pipelineRunActor.getSnapshot();
      expect(snap.value).toBe('submitting');
      expect(snap.context.jobId).toBeNull();
      expect(get(runState).running).toBe(true);
      expect(marks()).toEqual({ a: 'idle', b: 'idle' });
      expect(get(canvasPipelineId)).toBeNull();
      expect(get(flashToast)).toBeNull();
    },
  );

  it('takes on the opened pipeline\'s id over a canvas that held another job', async () => {
    dispatchRestore('pipe-old', { nodes: [{ id: 'a', type: 'method' }] }, {
      a: row({ status: 'completed', run_ids: ['r-old'] }) as BackendNodeState,
    });
    await jobIdMirrorSettled();
    expect(get(canvasPipelineId)).toBe('pipe-old');
    answer = 404;

    expect(await openPipelineInCanvas('pipe-1', 'P')).toBe(true);
    await new Promise(r => setTimeout(r, 0));

    expect(pipelineRunActor.getSnapshot().context.jobId).toBeNull();
    expect(get(canvasPipelineId)).toBe('pipe-1');
  });

  it('leaves the load\'s notice up in place of its own flash', async () => {
    fetchPipelineDocument.mockResolvedValueOnce({
      ...DOC,
      links: [{ source: 'a', target: 'b', target_slot: 'data', targetHandle: 'other' }],
    });

    expect(await openPipelineInCanvas('pipe-1', 'P')).toBe(true);

    expect(pipelineRunActor.getSnapshot().value).toBe('done');
    expect(get(flashToast)).toMatchObject({ kind: 'error' });
    expect(get(flashToast)?.message).toMatch(/^Left out 1 link/);
  });
});

describe('Watch in Canvas reads the status the same way', () => {
  it('restores a pipeline that has ended since History listed it', async () => {
    expect(await watchPipelineInCanvas('pipe-1', 'P')).toBe(true);

    expect(pipelineRunActor.getSnapshot().value).toBe('done');
    expect(marks()).toEqual({ a: 'completed', b: 'failed' });
    expect(get(runState).running).toBe(false);
    expect(get(canvasPipelineId)).toBe('pipe-1');
    expect(get(flashToast)?.message).toBe('Loaded P into canvas with its last run');
  });

  it('attaches as before when the status cannot be read, leaving it to the poller', async () => {
    answer = 'reject';

    expect(await watchPipelineInCanvas('pipe-1', 'P')).toBe(true);

    const snap = pipelineRunActor.getSnapshot();
    expect(snap.value).toBe('polling');
    expect(snap.context.jobId).toBe('pipe-1');
    expect(get(canvasPipelineId)).toBe('pipe-1');
    expect(get(flashToast)?.message).toBe('Watching P in canvas');
  });

  it('keeps the document only when the ended pipeline\'s steps do not match it, as Open does', async () => {
    answer = { ...ENDED, node_states: { a: ENDED.node_states.a } };

    expect(await watchPipelineInCanvas('pipe-1', 'P')).toBe(true);

    const snap = pipelineRunActor.getSnapshot();
    expect(snap.value).toBe('idle');
    expect(snap.context.nodeRefs).toEqual({});
    expect(marks()).toEqual({ a: 'idle', b: 'idle' });
    expect(get(canvasPipelineId)).toBe('pipe-1');
    expect(get(flashToast)).toMatchObject({
      kind: 'info',
      message: 'Loaded P into canvas; its last run could not be read: its steps do not match this document',
    });
  });
});

describe('restored marks', () => {
  /** Open the ended pipeline and edit it. */
  async function openAndEdit(): Promise<void> {
    await openPipelineInCanvas('pipe-1', 'P');
    expect(marks()).toEqual({ a: 'completed', b: 'failed' });
    pushState();
    updateNodeData('a', { paramValues: { threshold: 2 } });
    pipelineName.set('P edited');
  }

  it('stay through an edit', async () => {
    await openAndEdit();

    expect(marks()).toEqual({ a: 'completed', b: 'failed' });
    expect(pipelineRunActor.getSnapshot().value).toBe('done');
  });

  it('are replaced by Run: the new run\'s nodes start without them', async () => {
    await openAndEdit();

    dispatchRun({ nodes: DOC.nodes.map(n => ({ id: n.id, type: n.type })) });
    await vi.waitFor(() => {
      expect(pipelineRunActor.getSnapshot().value).toBe('submitting');
    });

    expect(marks()).toEqual({ a: 'idle', b: 'idle' });
    expect(get(runState).running).toBe(true);
  });

  it('are replaced by Clear', async () => {
    await openAndEdit();

    await clearRunState();

    expect(pipelineRunActor.getSnapshot().value).toBe('idle');
    expect(marks()).toEqual({ a: 'idle', b: 'idle' });
  });
});

describe('whether a status answer is about the document\'s steps', () => {
  const states = (...ids: string[]) => Object.fromEntries(ids.map(id => [id, {}]));

  it.each([
    ['the same method nodes', states('a', 'b'), true],
    ['the same method nodes and a system node of the document', states('a', 'b', 'sel'), true],
    ['a node the document does not have', states('a', 'b', 'z'), false],
    ['a method node missing', states('a'), false],
    ['nothing at all', states(), false],
  ])('%s', (_what, nodeStates, matches) => {
    expect(statusMatchesDocument(DOC, nodeStates)).toBe(matches);
  });
});
