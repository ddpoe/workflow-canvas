/**
 * The pipeline machine's RESTORE event: an ended pipeline opened on the
 * canvas shows each node as it ended.
 *
 * RESTORE goes from `idle` or `done` straight to `done`: it spawns the node
 * actors as ATTACH does and puts each into the end state its record gives,
 * with no poller, no `running` phase and no log stream. The end state comes
 * from the one mapper the poller uses, so restoring an answer and watching
 * the same answer arrive on the pipeline's last tick leave every node the
 * same; the property test below holds the two paths together.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createActor,
  fromCallback,
  fromPromise,
  type AnyActorRef,
  type EventObject,
  type InspectionEvent,
} from 'xstate';
import { makePipelineRunMachine } from '../pipelineRun.machine';
import { makeNodeRunMachine, type NodeRunActor } from '../nodeRun.machine';
import { pollNodeStatus, restoreNodeStates, type BackendNodeState } from '../services';
import { NO_REMOTE_PUSH, type PushField } from '../../__fixtures__/timelines';

/** One status row as the server sends it: the push fields are always present. */
function row(state: Omit<BackendNodeState, PushField>): BackendNodeState {
  return { ...NO_REMOTE_PUSH, ...state };
}

/**
 * Every recorded end state a node of an ended pipeline can have: each
 * status, each cancel reason, a cache hit, mixed, with and without a
 * started run.
 */
const ENDED: Record<string, BackendNodeState> = {
  ok: row({ status: 'completed', run_ids: ['r-ok'], newest_started_run_id: 'r-ok', tally: { running: 0, completed: 2, failed: 0 } }),
  ok_no_tally: row({ status: 'completed', run_ids: ['r-ok2'] }),
  ok_newest_not_first: row({ status: 'completed', run_ids: ['r-old', 'r-new'], newest_started_run_id: 'r-new', tally: { running: 0, completed: 2, failed: 0 } }),
  mixed: row({ status: 'mixed', run_ids: ['r-m1', 'r-m2'], newest_started_run_id: 'r-m2', tally: { running: 0, completed: 1, failed: 1 }, error: 'sample s2 failed' }),
  failed: row({ status: 'failed', run_ids: ['r-f'], newest_started_run_id: 'r-f', error: 'boom', tally: { running: 0, completed: 0, failed: 1 } }),
  failed_no_newest: row({ status: 'failed', run_ids: ['r-f2'], error: 'segfault' }),
  user_mid_run: row({ status: 'cancelled', cancel_reason: 'user', run_ids: ['r-u'], newest_started_run_id: 'r-u' }),
  user_never_started: row({ status: 'cancelled', cancel_reason: 'user', run_ids: ['r-u2'] }),
  upstream: row({ status: 'cancelled', cancel_reason: 'upstream_failed', run_ids: ['r-up'], upstream_node_id: 'failed', upstream_run_id: 'r-f' }),
  upstream_run_only: row({ status: 'cancelled', cancel_reason: 'upstream_failed', run_ids: ['r-up2'], cancelled_due_to_run_id: 'r-f2' }),
  not_run: row({ status: 'cancelled', cancel_reason: 'not_run', run_ids: ['r-nr'] }),
  interrupted: row({ status: 'cancelled', cancel_reason: 'interrupted', run_ids: ['r-i'], newest_started_run_id: 'r-i' }),
  engine_failed: row({ status: 'cancelled', cancel_reason: 'engine_failed', run_ids: ['r-e'] }),
  unknown_reason: row({ status: 'cancelled', cancel_reason: 'paused', run_ids: ['r-p'] }),
  no_reason: row({ status: 'cancelled', run_ids: ['r-n'] }),
  cache_hit: row({ status: 'completed', run_ids: ['r-audit'], cache_hit: true, cache_key: 'key-1', original_run_id: 'r-orig', tally: { running: 0, completed: 1, failed: 0 } }),
  no_record: row({ status: 'no_record' }),
  cleared: row({ status: 'cleared', cleared_reason: 'a later draft run replaced its results' }),
};

const DOC = {
  nodes: [{ id: 'sel', type: 'input_selector' }, ...Object.keys(ENDED).map(id => ({ id, type: 'method' }))],
};

/** The ended pipeline's status answer: the run thread has exited. */
const STATUS = { overall_status: 'failed', thread_alive: false, node_states: ENDED };

type Stream = { runId: string };
type Poller = { jobId: string | null };

function start(opts: { streams: Stream[]; pollers?: Poller[]; inspect?: (e: InspectionEvent) => void }) {
  const streaming = fromCallback<EventObject, { runId: string }>(({ input }) => {
    opts.streams.push({ runId: input.runId });
    return () => {};
  });
  const poll = opts.pollers
    ? fromCallback<EventObject, { jobId: string | null }>(({ input }) => {
        opts.pollers!.push({ jobId: input.jobId });
        return () => {};
      })
    : pollNodeStatus;
  const m = makePipelineRunMachine().provide({
    actors: {
      submitPipeline: fromPromise(async () => ({ jobId: 'new-run' })) as never,
      pollNodeStatus: poll as never,
      streamingActor: streaming as never,
      nodeRunActor: makeNodeRunMachine().provide({ actors: { streamingActor: streaming as never } }) as never,
      awaitAllCommitted: fromPromise(async () => {}),
    },
  });
  const actor = createActor(m, { input: { pipeline: { nodes: [] } }, inspect: opts.inspect });
  actor.start();
  return actor;
}

/** What a node shows and keeps: compared between the two paths. */
function shown(ref: NodeRunActor) {
  const s = ref.getSnapshot();
  const c = s.context;
  return {
    value: s.value,
    runId: c.runId,
    tally: c.tally,
    finalTally: c.finalTally,
    cancelReason: c.cancelReason,
    error_message: c.error_message,
    error_traceback: c.error_traceback,
    upstreamNodeId: c.upstreamNodeId,
    upstreamRunId: c.upstreamRunId,
    cacheKey: c.cacheKey,
    originalRunId: c.originalRunId,
  };
}

/** Watch the ended pipeline: ATTACH, then the poller's one terminal tick. */
async function watched() {
  const actor = start({ streams: [] });
  actor.send({ type: 'ATTACH', jobId: 'pipe-1', pipeline: DOC });
  await vi.waitFor(() => expect(actor.getSnapshot().value).toBe('done'), { timeout: 3000 });
  return actor;
}

function restored(opts: { streams?: Stream[]; pollers?: Poller[]; inspect?: (e: InspectionEvent) => void } = {}) {
  const actor = start({ streams: opts.streams ?? [], pollers: opts.pollers, inspect: opts.inspect });
  actor.send({ type: 'RESTORE', jobId: 'pipe-1', pipeline: DOC, nodes: restoreNodeStates(ENDED) });
  return actor;
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn(async (url: string) => {
    if (String(url).startsWith('/api/workflow/status/')) {
      return { ok: true, status: 200, json: async () => STATUS };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  });
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('pipelineRun RESTORE (an ended pipeline opened on the canvas)', () => {
  it('restoring an answer leaves every node as watching it to the end does (cleared excepted)', async () => {
    const live = await watched();
    const back = restored();
    const liveRefs = live.getSnapshot().context.nodeRefs;
    const backRefs = back.getSnapshot().context.nodeRefs;
    expect(Object.keys(backRefs).sort()).toEqual(Object.keys(liveRefs).sort());
    for (const id of Object.keys(ENDED)) {
      if (id === 'cleared') continue;
      expect({ id, ...shown(backRefs[id]) }).toEqual({ id, ...shown(liveRefs[id]) });
    }
    // Spot checks on what the property compares.
    expect(shown(backRefs.ok_newest_not_first).runId).toBe('r-new');
    expect(shown(backRefs.ok_no_tally).finalTally).toEqual({ running: 0, completed: 1, failed: 0 });
    expect(shown(backRefs.mixed)).toMatchObject({ value: 'completed_with_failures', error_message: 'sample s2 failed' });
    expect(shown(backRefs.user_mid_run)).toMatchObject({ value: { cancelled: 'becauseUser' }, runId: 'r-u' });
    expect(shown(backRefs.user_never_started).runId).toBeUndefined();
    expect(shown(backRefs.cache_hit)).toMatchObject({ value: 'cached', runId: undefined, cacheKey: 'key-1' });
    // A watched node the record says nothing about leaves `queued` for no mark.
    expect(shown(liveRefs.no_record).value).toBe('idle');
    expect(shown(backRefs.no_record).value).toBe('idle');
    // Cleared is restore-only: the live path does not forward it.
    expect(backRefs.cleared.getSnapshot().value).toBe('cleared');
    expect(backRefs.cleared.getSnapshot().context.clearedReason).toBe('a later draft run replaced its results');
    expect(liveRefs.cleared.getSnapshot().value).toBe('queued');
    live.stop();
    back.stop();
  });

  it.each(['idle', 'done'] as const)(
    'from %s: lands in done; no poller, no node through running, no log stream',
    async from => {
      const streams: Stream[] = [];
      const pollers: Poller[] = [];
      const nodeValues: unknown[] = [];
      const machineValues: unknown[] = [];
      const inspect = (e: InspectionEvent) => {
        if (e.type !== '@xstate.snapshot') return;
        const ref = e.actorRef as AnyActorRef;
        const value = (e.snapshot as { value?: unknown }).value;
        if (ref.id.startsWith('node:')) nodeValues.push(value);
        else if (ref.sessionId === e.rootId) machineValues.push(value);
      };
      const actor = start({ streams, pollers, inspect });
      if (from === 'done') {
        actor.send({ type: 'RESTORE', jobId: 'pipe-0', pipeline: { nodes: [{ id: 'old' }] }, nodes: {} });
        expect(actor.getSnapshot().value).toBe('done');
      }
      const oldRefs = Object.values(actor.getSnapshot().context.nodeRefs);

      actor.send({ type: 'RESTORE', jobId: 'pipe-1', pipeline: DOC, nodes: restoreNodeStates(ENDED) });
      await new Promise(r => setTimeout(r, 0));

      const snap = actor.getSnapshot();
      expect(snap.value).toBe('done');
      expect(snap.context.jobId).toBe('pipe-1');
      expect(snap.context.pipeline).toBe(DOC);
      // Method nodes only; the input selector gets no actor.
      expect(Object.keys(snap.context.nodeRefs).sort()).toEqual(Object.keys(ENDED).sort());
      for (const ref of oldRefs) expect(ref.getSnapshot().status).not.toBe('active');
      expect(machineValues).not.toContain('polling');
      expect(nodeValues).not.toContain('running');
      expect(nodeValues).not.toContain('queued');
      expect(streams).toEqual([]);
      expect(pollers).toEqual([]);
      expect(fetchMock).not.toHaveBeenCalled();
      actor.stop();
    },
  );

  it.each(['watched', 'restored'] as const)(
    'after a %s pipeline ends, Run starts a new run and Clear resets',
    async path => {
      const actor = path === 'watched' ? await watched() : restored();
      const ended = Object.values(actor.getSnapshot().context.nodeRefs);
      actor.send({ type: 'RUN_CLICKED', pipeline: { nodes: [{ id: 'fresh', type: 'method' }] } });
      await vi.waitFor(() => expect(actor.getSnapshot().value).toBe('polling'));
      const run = actor.getSnapshot();
      expect(run.context.jobId).toBe('new-run');
      expect(run.context.nodeRefs.fresh.getSnapshot().value).toBe('queued');
      for (const ref of ended) expect(ref.getSnapshot().status).not.toBe('active');

      const running = Object.values(run.context.nodeRefs);
      actor.send({ type: 'RESET' });
      const reset = actor.getSnapshot();
      expect(reset.value).toBe('idle');
      expect(reset.context.jobId).toBeNull();
      expect(reset.context.nodeRefs).toEqual({});
      for (const ref of running) expect(ref.getSnapshot().status).not.toBe('active');
      actor.stop();
    },
  );

  it('Clear straight after a restore resets', () => {
    const actor = restored();
    const refs = Object.values(actor.getSnapshot().context.nodeRefs);
    actor.send({ type: 'RESET' });
    expect(actor.getSnapshot().value).toBe('idle');
    expect(actor.getSnapshot().context.jobId).toBeNull();
    for (const ref of refs) expect(ref.getSnapshot().status).not.toBe('active');
    actor.stop();
  });
});
