/**
 * A node the status route first reports as a cache hit, through the real
 * poller.
 *
 * While a pipeline runs, the route marks a node as a cache hit as soon as
 * the rows it has so far are all completed, so the mark can arrive before
 * the node's other samples have rows. `cached` is the node's outcome when
 * nothing later arrives, and it takes a later running, failed or cancelled
 * answer. A node that stays cached never opens a log stream.
 *
 * A cancelled answer also names the node's newest run that started, which
 * the node keeps as its run; a node none of whose runs started keeps none.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createActor, fromCallback, fromPromise, type EventObject } from 'xstate';
import { makePipelineRunMachine } from '../pipelineRun.machine';
import { makeNodeRunMachine } from '../nodeRun.machine';
import { pollNodeStatus } from '../services';

type Answer = {
  overall_status: string;
  thread_alive: boolean;
  node_states: Record<string, Record<string, unknown>>;
};

const CACHED = {
  status: 'completed',
  run_ids: ['r1'],
  tally: { running: 0, completed: 1, failed: 0 },
  cache_hit: true,
  cache_key: 'key-1',
  original_run_id: 'r-orig',
  newest_started_run_id: 'r1',
};

function running(nodes: Answer['node_states']): Answer {
  return { overall_status: 'running', thread_alive: true, node_states: nodes };
}

/** The status route's answers, one per poll; the last one repeats. */
let answers: Answer[] = [];
let polls = 0;

function start(streams: string[]) {
  const streaming = fromCallback<EventObject, { runId: string }>(({ input }) => {
    streams.push(input.runId);
    return () => {};
  });
  const m = makePipelineRunMachine().provide({
    actors: {
      submitPipeline: fromPromise(async () => ({ jobId: 'own-run' })) as never,
      pollNodeStatus: pollNodeStatus as never,
      streamingActor: streaming as never,
      nodeRunActor: makeNodeRunMachine().provide({
        actors: { streamingActor: streaming as never },
      }) as never,
      awaitAllCommitted: fromPromise(async () => {}),
    },
  });
  const actor = createActor(m, { input: { pipeline: { nodes: [] } } });
  actor.start();
  return actor;
}

/** One poll: the next answer is fetched and its events are delivered. */
async function nextPoll() {
  await vi.advanceTimersByTimeAsync(1000);
}

beforeEach(() => {
  vi.useFakeTimers();
  polls = 0;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).startsWith('/api/workflow/status/')) {
      const answer = answers[Math.min(polls, answers.length - 1)];
      polls += 1;
      return { ok: true, status: 200, json: async () => answer };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  }));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('a node first reported as a cache hit', () => {
  it('takes a later running answer, then the cancelled one with its reason', async () => {
    answers = [
      running({ n: CACHED }),
      running({
        n: {
          status: 'running',
          run_ids: ['r2', 'r1'],
          tally: { running: 1, completed: 1, failed: 0 },
          newest_started_run_id: 'r2',
        },
      }),
      {
        overall_status: 'cancelled',
        thread_alive: false,
        node_states: {
          n: {
            status: 'cancelled',
            cancel_reason: 'user',
            run_ids: ['r2', 'r1'],
            tally: { running: 0, completed: 1, failed: 0, cancelled: 1 },
            newest_started_run_id: 'r2',
          },
        },
      },
    ];
    const streams: string[] = [];
    const actor = start(streams);
    actor.send({ type: 'ATTACH', jobId: 'pipe-1', pipeline: { nodes: [{ id: 'n' }] } });
    const node = () => actor.getSnapshot().context.nodeRefs.n.getSnapshot();

    await vi.advanceTimersByTimeAsync(0);
    expect(node().value).toBe('cached');
    expect(streams).toEqual([]);

    await nextPoll();
    expect(node().value).toBe('running');
    expect(streams).toEqual(['r2']);

    await nextPoll();
    expect(node().value).toEqual({ cancelled: 'becauseUser' });
    expect(node().context.runId).toBe('r2');
    actor.stop();
  });

  it('takes a later failed answer', async () => {
    answers = [
      running({ n: CACHED }),
      {
        overall_status: 'failed',
        thread_alive: false,
        node_states: {
          n: {
            status: 'failed',
            error: 'boom',
            run_ids: ['r2', 'r1'],
            tally: { running: 0, completed: 0, failed: 1 },
            newest_started_run_id: 'r2',
          },
        },
      },
    ];
    const actor = start([]);
    actor.send({ type: 'ATTACH', jobId: 'pipe-1', pipeline: { nodes: [{ id: 'n' }] } });
    await vi.advanceTimersByTimeAsync(0);
    expect(actor.getSnapshot().context.nodeRefs.n.getSnapshot().value).toBe('cached');

    await nextPoll();
    // The poller shows the node running for a moment before its ending.
    await vi.advanceTimersByTimeAsync(200);
    const snap = actor.getSnapshot().context.nodeRefs.n.getSnapshot();
    expect(snap.value).toBe('failed');
    expect(snap.context.error_message).toBe('boom');
    actor.stop();
  });

  it('stays cached, and opens no log stream, when nothing later arrives', async () => {
    answers = [
      running({ n: CACHED }),
      { overall_status: 'completed', thread_alive: false, node_states: { n: CACHED } },
    ];
    const streams: string[] = [];
    const actor = start(streams);
    actor.send({ type: 'ATTACH', jobId: 'pipe-1', pipeline: { nodes: [{ id: 'n' }] } });
    await vi.advanceTimersByTimeAsync(0);
    await nextPoll();
    await nextPoll();

    expect(actor.getSnapshot().value).toBe('done');
    const snap = actor.getSnapshot().context.nodeRefs.n.getSnapshot();
    expect(snap.value).toBe('cached');
    expect(snap.context.originalRunId).toBe('r-orig');
    expect(streams).toEqual([]);
    actor.stop();
  });

  it('is stopped by a new Run once the pipeline has ended, and the new run has a live node of its own', async () => {
    answers = [
      running({ n: CACHED }),
      { overall_status: 'completed', thread_alive: false, node_states: { n: CACHED } },
    ];
    const actor = start([]);
    actor.send({ type: 'ATTACH', jobId: 'pipe-1', pipeline: { nodes: [{ id: 'n' }] } });
    await vi.advanceTimersByTimeAsync(0);
    await nextPoll();
    await nextPoll();
    expect(actor.getSnapshot().value).toBe('done');
    const old = actor.getSnapshot().context.nodeRefs.n;
    expect(old.getSnapshot().value).toBe('cached');
    expect(old.getSnapshot().status).toBe('active');

    actor.send({ type: 'RUN_CLICKED', pipeline: { nodes: [{ id: 'n' }] } });
    await vi.advanceTimersByTimeAsync(0);

    expect(old.getSnapshot().status).toBe('stopped');
    const fresh = actor.getSnapshot().context.nodeRefs.n;
    expect(fresh).not.toBe(old);
    expect(fresh.getSnapshot().status).toBe('active');
    actor.stop();
  });

  it('stays cached when the user stops the pipeline', async () => {
    answers = [running({ n: CACHED, q: { status: 'pending' } })];
    const actor = start([]);
    actor.send({
      type: 'ATTACH', jobId: 'pipe-1', pipeline: { nodes: [{ id: 'n' }, { id: 'q' }] },
    });
    await vi.advanceTimersByTimeAsync(0);
    const refs = actor.getSnapshot().context.nodeRefs;
    expect(refs.n.getSnapshot().value).toBe('cached');

    actor.send({ type: 'USER_STOP' });
    expect(refs.n.getSnapshot().value).toBe('cached');
    expect(refs.q.getSnapshot().value).toEqual({ cancelled: 'becauseUser' });
    actor.stop();
  });
});

describe('a node the route reports as cancelled', () => {
  it('keeps its newest started run as its run, or none when none started', async () => {
    answers = [
      {
        overall_status: 'cancelled',
        thread_alive: false,
        node_states: {
          started: {
            status: 'cancelled',
            cancel_reason: 'user',
            run_ids: ['r8', 'r9'],
            tally: { running: 0, completed: 1, failed: 0, cancelled: 1 },
            newest_started_run_id: 'r9',
          },
          never: {
            status: 'cancelled',
            cancel_reason: 'not_run',
            run_ids: ['r10'],
            tally: { running: 0, completed: 0, failed: 0, cancelled: 1 },
            newest_started_run_id: null,
          },
        },
      },
    ];
    const actor = start([]);
    actor.send({
      type: 'ATTACH', jobId: 'pipe-1',
      pipeline: { nodes: [{ id: 'started' }, { id: 'never' }] },
    });
    await vi.advanceTimersByTimeAsync(0);

    const refs = actor.getSnapshot().context.nodeRefs;
    expect(refs.started.getSnapshot().value).toEqual({ cancelled: 'becauseUser' });
    expect(refs.started.getSnapshot().context.runId).toBe('r9');
    expect(refs.never.getSnapshot().value).toEqual({ cancelled: 'notRun' });
    expect(refs.never.getSnapshot().context.runId).toBeUndefined();
    actor.stop();
  });
});
