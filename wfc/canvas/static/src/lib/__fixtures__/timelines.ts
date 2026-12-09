/**
 * Shared timeline fixtures.
 *
 * Each timeline is an ordered sequence of `{ delayMs, payload }`
 * entries. The Playwright route-replay helper (`route-replay.ts`)
 * intercepts `/api/workflow/status/:jobId` and serves the next entry's
 * `payload` after `delayMs` has elapsed since the previous tick.
 *
 * The payload type is the **generated** `WorkflowStatusResponse` from
 * `src/lib/types/api.ts`, so any backend rename/removal of a field
 * makes these fixtures fail tsc.
 */
import type { components } from '../types/api';
import type { RouteReplayOptions, SSEStreamFixture } from './route-replay';
import type { RunStatusEvent } from '../machines/services';

// Recorded SSE stream fixtures.  Each JSON file
// is produced by `wfc/canvas/static/scripts/record-sse.ts` against the
// dev server.  Imported here as JSON so vitest + Playwright can both
// consume them via the shared catalog.
import streamingFixture from '../../../tests/e2e/fixtures/sse-streams/streaming.json' with { type: 'json' };
import streamingLongFixture from '../../../tests/e2e/fixtures/sse-streams/streaming-long.json' with { type: 'json' };
import faultOnStreamFixture from '../../../tests/e2e/fixtures/sse-streams/fault-on-stream.json' with { type: 'json' };
import faultMidStreamFixture from '../../../tests/e2e/fixtures/sse-streams/fault-mid-stream.json' with { type: 'json' };
import streamingCancelledFixture from '../../../tests/e2e/fixtures/sse-streams/streaming-cancelled.json' with { type: 'json' };

export type WorkflowStatusResponse =
  components['schemas']['WorkflowStatusResponse'];

export interface TimelineFrame {
  delayMs: number;
  payload: WorkflowStatusResponse;
}

export type Timeline = TimelineFrame[];

/**
 * Behavior catalog row.
 *
 * One entry per polling-driven behavior.  Both
 * test layers iterate the same catalog object — Vitest feeds the
 * timeline frames through `runStatusToNodeState` and asserts the
 * emitted event sequence matches `expectedEvents`; Playwright sets
 * up route-replay against `timeline` (with `routeOptions` overrides
 * for pre-run rejection rows), navigates with `?fixture=<fixtureKey>`,
 * and asserts on rendered DOM (per-row assertion logic stays in
 * `behaviors.spec.ts` — keeps Playwright imports out of this file).
 */
export interface BehaviorRow {
  /** Stable name; matches the catalog key.  Used as PNG filename and test id. */
  name: string;
  /**
   * Canvas seed key consumed by `seed.ts::seedFixture`.  Determines
   * how many nodes (and what kind) the canvas mounts before run.
   */
  fixtureKey: string;
  /** Polling timeline.  May be empty for pre-run rejection rows. */
  timeline: Timeline;
  /**
   * Optional per-row Playwright route overrides.  Used by `zeroJobDAG`
   * to make `/api/workflow/validate` return 200 + `{valid: false, ...}`.
   */
  routeOptions?: RouteReplayOptions;
  /**
   * Per-frame, per-node-key array of expected events.  Each frame's
   * inner array iterates that frame's `node_states` in `Object.keys`
   * order and contains the event `runStatusToNodeState` should emit
   * for each entry (or `null` for "no event").  `services.behaviors.test.ts`
   * deep-equals against this.  Omit for rows that skip the bridge layer
   * (e.g. `zeroJobDAG`).
   */
  expectedEvents?: (RunStatusEvent | null)[][];
  /**
   * When true, the parameterized Vitest test calls `it.skip` for this
   * row — used by `zeroJobDAG` (the bridge is never reached because
   * polling never starts).
   */
  skipVitest?: boolean;
  /**
   * Optional recorded SSE stream replayed by
   * the e2e test against `/api/wfc/run/<runId>/stream-logs`.  When set,
   * `route-replay.ts` swaps the default single-frame stub for a
   * delayMs-paced replay.  Polling-only rows omit this.
   */
  sseStream?: SSEStreamFixture;
}

export type NodeRunState = components['schemas']['NodeRunState'];

/** The per-node push fields the server sends on every node state. */
export type PushField = 'push_state' | 'push_pending_count' | 'push_failed_count';

/**
 * The push fields as the server sends them with no remote configured
 * (every fixture project): `deferred` with zero counts. See
 * `run_state.py::settle_unstarted_nodes` and `_aggregate_push` on an
 * empty bucket.
 */
export const NO_REMOTE_PUSH: Pick<NodeRunState, PushField> = {
  push_state: 'deferred',
  push_pending_count: 0,
  push_failed_count: 0,
};

/** A node state as a timeline writes it: the push fields may be left out. */
export type NodeRunStateInput = Omit<NodeRunState, PushField> &
  Partial<Pick<NodeRunState, PushField>>;

/** Complete one node state with the push fields the server always sends. */
export function nodeState(state: NodeRunStateInput): NodeRunState {
  return { ...NO_REMOTE_PUSH, ...state };
}

// Helper: build a base response of the right shape so each frame stays
// readable.  Keeps the noise out of individual timelines.
function frame(
  overall: string,
  node_states: Record<string, NodeRunStateInput>,
): WorkflowStatusResponse {
  return {
    job_id: 'job-fixture',
    overall_status: overall,
    node_states: Object.fromEntries(
      Object.entries(node_states).map(([id, s]) => [id, nodeState(s)]),
    ),
    thread_alive: overall === 'running' || overall === 'pending',
    log: '',
    error: null,
  };
}

// A single method node walks the happy path
// pending -> running -> completed.  The `running` frame must be
// observable in the UI; the 150ms setTimeout defer in
// `services.ts` covers that.
export const normalSucceededTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
    }),
  },
  {
    delayMs: 80,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
    }),
  },
  {
    delayMs: 80,
    payload: frame('completed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
    }),
  },
];

// Cache-hit run.  The backend reports
// `status: 'completed'` plus the cache-hit fields on the very first
// tick; the bridge must short-circuit to CACHE_HIT and the
// MethodPanel must render the cache-hit banner with `originalRunId`
// instead of stranding on "Connecting…".
export const cacheHitTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('completed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-cache-1'],
        tally: { running: 0, completed: 1, failed: 0 },
        cache_hit: true,
        original_run_id: 'run-original-42',
        cache_key: 'cache-key-abc',
      },
    }),
  },
];

// Silent fast-completed run: `completed` (NOT cache-hit) lands on the
// very first poll tick, so RUN_OK arrives before a streaming child ever
// connects. The Inspector therefore takes the historical-fetch fallback
// (no live streaming actor). Paired with `silentTerminalSSE` below — a
// stream that carries a single `terminal` frame and no stdout/stderr —
// this is the "silent + fast" combination that must not strand the
// Output tab on "Connecting…".
export const silentFastCompletedTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('completed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-silent-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
    }),
  },
];

// Output-less historical stream: one `terminal` frame, no stdout/stderr.
// The `delayMs` is load-bearing — the frame must arrive on a macrotask
// *after* the fallback effect's microtask self-reschedule would fire
// `es.close()`, so a fallback that closes on that microtask drops it
// and strands on "Connecting…". `status: 'success'` matches the backend's
// `_log_map_terminal_status` (it emits `success`, not `completed`).
export const silentTerminalSSE: SSEStreamFixture = {
  events: [
    {
      delayMs: 50,
      eventType: 'terminal',
      data: { status: 'success', error_message: null, error_traceback: null },
    },
  ],
};

// Two method nodes with different cadence so a single
// observable tick shows them in distinct statuses (one running, one
// still pending), then both reach distinct terminal states.
export const multiNodeTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 80,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-a-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 80,
    payload: frame('running', {
      method_a: {
        status: 'completed',
        run_ids: ['run-a-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
      method_b: {
        status: 'running',
        run_ids: ['run-b-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
    }),
  },
  {
    delayMs: 80,
    payload: frame('failed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-a-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
      method_b: {
        status: 'failed',
        run_ids: ['run-b-1'],
        tally: { running: 0, completed: 0, failed: 1 },
        error: 'method_b crashed',
      },
    }),
  },
];

// One method node + one system (input_selector) node.
// The status endpoint only includes method nodes in `node_states`, so
// the system node's silence is the absence of any status entry — the
// canvas must NOT decorate it.
export const systemNodeTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_only: { status: 'pending' },
    }),
  },
  {
    delayMs: 80,
    payload: frame('running', {
      method_only: {
        status: 'running',
        run_ids: ['run-x-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
    }),
  },
  {
    delayMs: 80,
    payload: frame('completed', {
      method_only: {
        status: 'completed',
        run_ids: ['run-x-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
    }),
  },
];

// ── Behavior catalog timelines ─────────────────────────────────────────
//
// Eight named behaviors covering the polling-driven rows of the
// catalog.  Each fixture is pinned to the actual backend shape
// (verified against `wfc/canvas/run_state.py::aggregate_pipeline_status`):
// per-node `error` is a single STRING, cancelled rows carry
// `upstream_node_id`/`upstream_run_id`/`cancelled_due_to_run_id`,
// `mixed` aggregate keeps the error from the failed sample.

// Row 1: cancelledByUpstreamFailure — A fails, B cancelled because of A.
// Bridge maps cancelled+upstream_node_id to UPSTREAM_FAILED;
// nodeRun.machine routes that to `cancelled.becauseUpstream`;
// MethodPanel renders `causality-banner[data-banner-kind="upstream"]`.
export const cancelledByUpstreamFailureTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 80,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-a-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 120,
    payload: frame('failed', {
      method_a: {
        status: 'failed',
        run_ids: ['run-a-1'],
        tally: { running: 0, completed: 0, failed: 1 },
        error: 'method_a crashed',
      },
      method_b: {
        status: 'cancelled',
        cancel_reason: 'upstream_failed',
        upstream_node_id: 'method_a',
        upstream_run_id: 'run-a-1',
        cancelled_due_to_run_id: 'run-a-1',
      },
    }),
  },
];

// Row 1b: refusedAtClaim -- A was refused at the claim, so it never ran:
// the status carries the failed row the pipeline-end walk wrote for it,
// with the refusal as its error, and B's cancelled row names A's node
// and run. The bridge maps B to UPSTREAM_FAILED against A, not
// USER_STOP, and the terminal frame ends polling.
const REFUSAL_TEXT =
  "Input slot 'data' of node 'method_a' is wired from 'sel', but the " +
  'claim was not handed it';

export const refusedAtClaimTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 120,
    payload: frame('failed', {
      method_a: {
        status: 'failed',
        run_ids: ['7'],
        tally: { running: 0, completed: 0, failed: 1 },
        error: REFUSAL_TEXT,
      },
      method_b: {
        status: 'cancelled',
        cancel_reason: 'upstream_failed',
        upstream_node_id: 'method_a',
        upstream_run_id: '7',
        cancelled_due_to_run_id: '7',
      },
    }),
  },
];

// Row 2: failedWithTraceback — single per-node `error` STRING containing
// a traceback-shaped multi-line message (the backend's per-node
// shape).  NOT `error_message` +
// `error_traceback` per-node — those flow only via SSE.
const TRACEBACK_TEXT =
  'Traceback (most recent call last):\n' +
  '  File "wfc/methods/method_a/run.py", line 42, in main\n' +
  '    raise ValueError("bad input column")\n' +
  'ValueError: bad input column';

export const failedWithTracebackTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
    }),
  },
  {
    delayMs: 80,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
    }),
  },
  {
    delayMs: 120,
    payload: frame('failed', {
      method_a: {
        status: 'failed',
        run_ids: ['run-1'],
        tally: { running: 0, completed: 0, failed: 1 },
        error: TRACEBACK_TEXT,
        error_run_id: 'run-1',
        error_sample: 'sample-001',
      },
    }),
  },
];

// Row 3: tallyProgression — running with the tally counter advancing
// across three frames.  Each TALLY event carries a distinct counter
// shape; the trajectory test asserts the sequence of counts is
// observed in order rather than using last-DOM-wins.
export const tallyProgressionTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-1'],
        tally: { running: 5, completed: 0, failed: 0 },
      },
    }),
  },
  {
    delayMs: 150,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-1'],
        tally: { running: 3, completed: 2, failed: 0 },
      },
    }),
  },
  {
    delayMs: 150,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-1'],
        tally: { running: 1, completed: 4, failed: 0 },
      },
    }),
  },
  {
    delayMs: 150,
    payload: frame('completed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-1'],
        tally: { running: 0, completed: 5, failed: 0 },
      },
    }),
  },
];

// Row 4: queuedBehindRunning — a single observable tick where A is
// running and B is still pending.  Distinct from
// `multiNodeTimeline` in that the trajectory test asserts on the
// pending/running co-occurrence rather than terminal divergence.
export const queuedBehindRunningTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 100,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-a-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 200,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-a-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 200,
    payload: frame('completed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-a-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
      method_b: {
        status: 'completed',
        run_ids: ['run-b-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
    }),
  },
];

// Row 5: errorMidGraph — three-node A->B->C: A completes, B fails with
// an error string, C is cancelled because of B.  Three substates
// rendering distinctly in a single timeline.
export const errorMidGraphTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
      method_b: { status: 'pending' },
      method_c: { status: 'pending' },
    }),
  },
  {
    delayMs: 100,
    payload: frame('running', {
      method_a: {
        status: 'completed',
        run_ids: ['run-a-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
      method_b: {
        status: 'running',
        run_ids: ['run-b-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
      method_c: { status: 'pending' },
    }),
  },
  {
    delayMs: 200,
    payload: frame('failed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-a-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
      method_b: {
        status: 'failed',
        run_ids: ['run-b-1'],
        tally: { running: 0, completed: 0, failed: 1 },
        error: 'method_b raised RuntimeError',
      },
      method_c: {
        status: 'cancelled',
        cancel_reason: 'upstream_failed',
        upstream_node_id: 'method_b',
        upstream_run_id: 'run-b-1',
        cancelled_due_to_run_id: 'run-b-1',
      },
    }),
  },
];

// Row 6: mixedStatus — one method node lands in `mixed` aggregate
// (some completed, some failed).  Backend bridges `mixed` -> RUN_OK
// with a tally whose `failed > 0`; nodeRun.machine routes that
// through the guarded `RUN_OK` -> `completed_with_failures` branch
// (the `running` state's `RUN_OK` transitions in nodeRun.machine.ts).
// MethodPanel reads `error_message` from context for both `failed` and
// `completed_with_failures` (MethodPanel's `nodeError`).  Pin the
// fixture to carry the per-node `error` from the failed sample, as
// `wfc/canvas/run_state.py::aggregate_pipeline_status` does.
export const mixedStatusTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: { status: 'pending' },
    }),
  },
  {
    delayMs: 100,
    payload: frame('running', {
      method_a: {
        status: 'running',
        run_ids: ['run-1'],
        tally: { running: 4, completed: 0, failed: 0 },
      },
    }),
  },
  {
    delayMs: 200,
    payload: frame('running', {
      method_a: {
        status: 'mixed',
        run_ids: ['run-1'],
        tally: { running: 0, completed: 3, failed: 1 },
        error: 'sample-007 raised KeyError',
        error_run_id: 'run-1',
        error_sample: 'sample-007',
      },
    }),
  },
];

// Row 7: partialCacheHit — two nodes: A completes via cache hit on
// frame 0, B walks pending->running->completed normally.  A renders
// the cache-hit banner (no streaming actor); B is a normal trajectory.
export const partialCacheHitTimeline: Timeline = [
  {
    delayMs: 0,
    payload: frame('running', {
      method_a: {
        status: 'completed',
        run_ids: ['run-cache-a'],
        tally: { running: 0, completed: 1, failed: 0 },
        cache_hit: true,
        original_run_id: 'run-original-a-7',
        cache_key: 'cache-key-a',
      },
      method_b: { status: 'pending' },
    }),
  },
  {
    delayMs: 100,
    payload: frame('running', {
      method_a: {
        status: 'completed',
        run_ids: ['run-cache-a'],
        tally: { running: 0, completed: 1, failed: 0 },
        cache_hit: true,
        original_run_id: 'run-original-a-7',
        cache_key: 'cache-key-a',
      },
      method_b: {
        status: 'running',
        run_ids: ['run-b-1'],
        tally: { running: 1, completed: 0, failed: 0 },
      },
    }),
  },
  {
    delayMs: 200,
    payload: frame('completed', {
      method_a: {
        status: 'completed',
        run_ids: ['run-cache-a'],
        tally: { running: 0, completed: 1, failed: 0 },
        cache_hit: true,
        original_run_id: 'run-original-a-7',
        cache_key: 'cache-key-a',
      },
      method_b: {
        status: 'completed',
        run_ids: ['run-b-1'],
        tally: { running: 0, completed: 1, failed: 0 },
      },
    }),
  },
];

// Row 8: zeroJobDAG — pre-run rejection.  The Playwright spec's
// `routeOptions` makes `/api/workflow/validate` return 200 with
// `{valid: false, errors: [...]}`; the canvas surfaces the validation
// error and never calls `/run`, so the polling timeline is never
// consumed.  Vitest skips this row (the bridge is never reached).
export const zeroJobDAGTimeline: Timeline = [];

// ── Catalog map ────────────────────────────────────────────────────────
//
// Single source of truth iterated by both test files.  Per-row
// `expectedEvents` shape: outer array is one entry per timeline frame;
// inner array is one entry per `Object.keys(node_states)` entry in that
// frame, in iteration order — matching how `services.behaviors.test.ts`
// loops.

export const behaviorCatalog: Record<string, BehaviorRow> = {
  cancelledByUpstreamFailure: {
    name: 'cancelledByUpstreamFailure',
    fixtureKey: 'two-methods-cancel',
    timeline: cancelledByUpstreamFailureTimeline,
    expectedEvents: [
      // Frame 0: both pending — no events.
      [null, null],
      // Frame 1: A running w/ tally -> TALLY; B still pending -> null.
      [
        { type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } },
        null,
      ],
      // Frame 2: A failed -> RUN_FAILED; B cancelled w/ upstream -> UPSTREAM_FAILED.
      [
        { type: 'RUN_FAILED', error_message: 'method_a crashed' },
        {
          type: 'UPSTREAM_FAILED',
          upstreamNodeId: 'method_a',
          upstreamRunId: 'run-a-1',
        },
      ],
    ],
  },
  refusedAtClaim: {
    name: 'refusedAtClaim',
    fixtureKey: 'two-methods-cancel',
    timeline: refusedAtClaimTimeline,
    expectedEvents: [
      // Frame 0: both pending -- no events.
      [null, null],
      // Frame 1: A failed with the refusal; B cancelled against A's run.
      [
        { type: 'RUN_FAILED', error_message: REFUSAL_TEXT },
        { type: 'UPSTREAM_FAILED', upstreamNodeId: 'method_a', upstreamRunId: '7' },
      ],
    ],
  },
  failedWithTraceback: {
    name: 'failedWithTraceback',
    fixtureKey: 'single-method',
    timeline: failedWithTracebackTimeline,
    expectedEvents: [
      [null], // pending
      [{ type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } }],
      [{ type: 'RUN_FAILED', error_message: TRACEBACK_TEXT }],
    ],
  },
  tallyProgression: {
    name: 'tallyProgression',
    fixtureKey: 'single-method',
    timeline: tallyProgressionTimeline,
    expectedEvents: [
      [{ type: 'TALLY', tally: { running: 5, completed: 0, failed: 0 } }],
      [{ type: 'TALLY', tally: { running: 3, completed: 2, failed: 0 } }],
      [{ type: 'TALLY', tally: { running: 1, completed: 4, failed: 0 } }],
      [
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 5, failed: 0 },
        },
      ],
    ],
  },
  queuedBehindRunning: {
    name: 'queuedBehindRunning',
    fixtureKey: 'two-methods',
    timeline: queuedBehindRunningTimeline,
    expectedEvents: [
      [null, null],
      [
        { type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } },
        null,
      ],
      [
        { type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } },
        null,
      ],
      [
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 1, failed: 0 },
        },
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 1, failed: 0 },
        },
      ],
    ],
  },
  errorMidGraph: {
    name: 'errorMidGraph',
    fixtureKey: 'three-methods-chain',
    timeline: errorMidGraphTimeline,
    expectedEvents: [
      [null, null, null],
      [
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 1, failed: 0 },
        },
        { type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } },
        null,
      ],
      [
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 1, failed: 0 },
        },
        { type: 'RUN_FAILED', error_message: 'method_b raised RuntimeError' },
        {
          type: 'UPSTREAM_FAILED',
          upstreamNodeId: 'method_b',
          upstreamRunId: 'run-b-1',
        },
      ],
    ],
  },
  mixedStatus: {
    name: 'mixedStatus',
    fixtureKey: 'single-method',
    timeline: mixedStatusTimeline,
    expectedEvents: [
      [null], // pending
      [{ type: 'TALLY', tally: { running: 4, completed: 0, failed: 0 } }],
      // mixed -> RUN_OK with tally.failed=1 + error_message from the
      // failed sample.  nodeRun guard routes to completed_with_failures
      // and assigns error_message into context, which the Inspector's
      // node-error-box reads via the same derivation as `failed`
      // (MethodPanel's `nodeError`).
      [
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 3, failed: 1 },
          error_message: 'sample-007 raised KeyError',
        },
      ],
    ],
  },
  partialCacheHit: {
    name: 'partialCacheHit',
    fixtureKey: 'two-methods',
    timeline: partialCacheHitTimeline,
    expectedEvents: [
      // Frame 0: A cache-hit short-circuit -> CACHE_HIT; B pending -> null.
      [
        {
          type: 'CACHE_HIT',
          cacheKey: 'cache-key-a',
          originalRunId: 'run-original-a-7',
        },
        null,
      ],
      // Frame 1: A still cache-hit (sticky); B running -> TALLY.
      [
        {
          type: 'CACHE_HIT',
          cacheKey: 'cache-key-a',
          originalRunId: 'run-original-a-7',
        },
        { type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } },
      ],
      // Frame 2: A still cache-hit; B completed -> RUN_OK.
      [
        {
          type: 'CACHE_HIT',
          cacheKey: 'cache-key-a',
          originalRunId: 'run-original-a-7',
        },
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 1, failed: 0 },
        },
      ],
    ],
  },
  zeroJobDAG: {
    name: 'zeroJobDAG',
    fixtureKey: 'single-method',
    timeline: zeroJobDAGTimeline,
    routeOptions: {
      validateResponse: {
        status: 200,
        body: { valid: false, errors: ['Pipeline has no nodes'],
          refusals: [{ nodeId: null, message: 'Pipeline has no nodes' }] },
      },
    },
    skipVitest: true,
  },

  // ── SSE rows ───────────────────────────────────────────────────────────
  //
  // These rows reuse the polling timeline from the streaming/fault demos
  // but layer a recorded SSE stream on top.  The Vitest counterpart
  // verifies catalog scaffolding (the streaming-machine state-flip
  // assertions live in `streaming.test.ts`); the e2e counterpart drives
  // a real EventSource against the recorded stream and asserts on DOM
  // outcomes.

  streamingConnecting: {
    name: 'streamingConnecting',
    fixtureKey: 'single-method-streaming',
    timeline: [
      {
        delayMs: 0,
        payload: frame('running', {
          method_a: {
            status: 'running',
            run_ids: ['run-stream-1'],
            tally: { running: 1, completed: 0, failed: 0 },
          },
        }),
      },
      {
        delayMs: 200,
        payload: frame('completed', {
          method_a: {
            status: 'completed',
            run_ids: ['run-stream-1'],
            tally: { running: 0, completed: 1, failed: 0 },
          },
        }),
      },
    ],
    sseStream: streamingFixture as unknown as SSEStreamFixture,
    expectedEvents: [
      [{ type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } }],
      [
        {
          type: 'RUN_OK',
          tally: { running: 0, completed: 1, failed: 0 },
        },
      ],
    ],
  },

  liveLogLineAppend: (() => {
    // A long run of `running` frames keeps the polling node-pill in
    // `running` while the paced SSE stream emits 5 stdout ticks ~2s
    // apart.  A short timeline would flip the node to `completed` ~250ms
    // after Run is clicked, and the gallery video would have no
    // progressive log-append motion to capture.  The polling cadence in
    // `services.ts::pollNodeStatus` is 1Hz, so each running frame covers
    // ~1s of the ~11s SSE replay window.
    const runningFrame: TimelineFrame = {
      delayMs: 0,
      payload: frame('running', {
        method_a: {
          status: 'running',
          run_ids: ['run-stream-1'],
          tally: { running: 1, completed: 0, failed: 0 },
        },
      }),
    };
    const completedFrame: TimelineFrame = {
      delayMs: 0,
      payload: frame('completed', {
        method_a: {
          status: 'completed',
          run_ids: ['run-stream-1'],
          tally: { running: 0, completed: 1, failed: 0 },
        },
      }),
    };
    // 14 running frames (1Hz polling × ~14s) gives the SSE replay's
    // terminal event (lands at ~11.1s) a comfortable margin before
    // polling flips the parent off `running` and tears down the
    // streaming child.  Without the margin, the race occasionally
    // completes polling first, the streaming machine never sees its
    // terminal frame, the MethodPanel falls through to the
    // historical-fetch fallback, and the badge briefly flashes back
    // to "Connecting…" instead of staying on "Terminal · success".
    const N_RUNNING = 14;
    const tallyEvent: RunStatusEvent = {
      type: 'TALLY',
      tally: { running: 1, completed: 0, failed: 0 },
    };
    const runOkEvent: RunStatusEvent = {
      type: 'RUN_OK',
      tally: { running: 0, completed: 1, failed: 0 },
    };
    return {
      name: 'liveLogLineAppend',
      fixtureKey: 'single-method-streaming',
      timeline: [
        ...Array.from({ length: N_RUNNING }, () => runningFrame),
        completedFrame,
      ],
      sseStream: streamingLongFixture as unknown as SSEStreamFixture,
      expectedEvents: [
        ...Array.from({ length: N_RUNNING }, () => [tallyEvent]),
        [runOkEvent],
      ],
    };
  })(),

  faultOnStream: {
    name: 'faultOnStream',
    fixtureKey: 'single-method-streaming',
    timeline: [
      {
        delayMs: 0,
        payload: frame('running', {
          method_a: {
            status: 'running',
            run_ids: ['run-fault-1'],
            tally: { running: 1, completed: 0, failed: 0 },
          },
        }),
      },
      {
        delayMs: 250,
        payload: frame('failed', {
          method_a: {
            status: 'failed',
            run_ids: ['run-fault-1'],
            tally: { running: 0, completed: 0, failed: 1 },
            error:
              'ValueError: simulated crash in faulty fixture',
          },
        }),
      },
    ],
    sseStream: faultOnStreamFixture as unknown as SSEStreamFixture,
    expectedEvents: [
      [{ type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } }],
      [
        {
          type: 'RUN_FAILED',
          error_message: 'ValueError: simulated crash in faulty fixture',
        },
      ],
    ],
  },

  // Streaming-then-crash gallery video.  Distinct from
  // `faultOnStream` (which crashes ~250ms after Run, no visible
  // progress).  This row keeps the run "running" for ~6s while the
  // SSE fixture emits 3 progressive stdout ticks before flipping to a
  // stderr crash + traceback + terminal:failed.  The Inspector's
  // node-error-box renders from polling's `error` string just like
  // `faultOnStream`.
  faultMidStream: (() => {
    const runningFrame: TimelineFrame = {
      delayMs: 0,
      payload: frame('running', {
        method_a: {
          status: 'running',
          run_ids: ['run-midfault-1'],
          tally: { running: 1, completed: 0, failed: 0 },
        },
      }),
    };
    const failedFrame: TimelineFrame = {
      delayMs: 0,
      payload: frame('failed', {
        method_a: {
          status: 'failed',
          run_ids: ['run-midfault-1'],
          tally: { running: 0, completed: 0, failed: 1 },
          error: 'RuntimeError: stream_fail: fatal at tick 3',
        },
      }),
    };
    const N_RUNNING = 6;
    const tallyEvent: RunStatusEvent = {
      type: 'TALLY',
      tally: { running: 1, completed: 0, failed: 0 },
    };
    const failedEvent: RunStatusEvent = {
      type: 'RUN_FAILED',
      error_message: 'RuntimeError: stream_fail: fatal at tick 3',
    };
    return {
      name: 'faultMidStream',
      fixtureKey: 'single-method-streaming',
      timeline: [
        ...Array.from({ length: N_RUNNING }, () => runningFrame),
        failedFrame,
      ],
      sseStream: faultMidStreamFixture as unknown as SSEStreamFixture,
      expectedEvents: [
        ...Array.from({ length: N_RUNNING }, () => [tallyEvent]),
        [failedEvent],
      ],
    };
  })(),

  cancelledByUserMidRun: {
    name: 'cancelledByUserMidRun',
    fixtureKey: 'single-method-streaming',
    timeline: [
      {
        delayMs: 0,
        payload: frame('running', {
          method_a: {
            status: 'running',
            run_ids: ['run-cancel-1'],
            tally: { running: 1, completed: 0, failed: 0 },
          },
        }),
      },
      {
        delayMs: 250,
        payload: frame('cancelled', {
          method_a: {
            status: 'cancelled',
            cancel_reason: 'user',
            run_ids: ['run-cancel-1'],
            tally: { running: 0, completed: 0, failed: 0 },
            error: 'Cancelled by user',
          },
        }),
      },
    ],
    sseStream: streamingCancelledFixture as unknown as SSEStreamFixture,
    // No upstream_node_id — this is a user-initiated cancel, distinct
    // from the upstream-failure cancel covered by
    // `cancelledByUpstreamFailure`.  Validated against the actual bridge
    // (services.ts -> runStatusToNodeState): a `cancelled` polling status
    // with no `upstream_node_id` maps to `{ type: 'USER_STOP' }` -- a
    // distinct event from RUN_FAILED so the state machine can route to a
    // user-cancelled terminal state without surfacing the cancel string
    // through the failure-error UI.
    expectedEvents: [
      [{ type: 'TALLY', tally: { running: 1, completed: 0, failed: 0 } }],
      [{ type: 'USER_STOP' }],
    ],
  },
};
