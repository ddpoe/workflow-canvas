/**
 * Per-node lifecycle machine.
 *
 * Implements a richer-than-backend chart. The chart distinguishes user-meaningful
 * outcomes that the backend `Run.status` enum collapses (`cancelled`
 * is one column in the DB but one state per reason here:
 * `cancelled.becauseUpstream`, `cancelled.becauseUser`,
 * `cancelled.notRun`, `cancelled.interrupted`, `cancelled.engineFailed`,
 * and `cancelled.unknownReason` for a reason the canvas does not know).
 *
 * Lifetime: one per canvas node. Spawned by `pipelineRunActor` on
 * entry to `preflight`/`polling`, and by its RESTORE; torn down when the
 * node is deleted from the canvas.
 *
 * Restore-only paths: RESTORE takes an `idle` node straight to the end
 * state its record gives (never through `running`), including `cleared`,
 * a draft-mode step whose draft's results were cleared. NO_RECORD takes a
 * `queued` node back to `idle` when its pipeline ended with no record of
 * it.
 *
 * Tests in `__tests__/nodeRun.test.ts` cover every transition.
 */
import { setup, assign, fromCallback, type ActorRefFrom, type CallbackActorLogic, type EventObject } from 'xstate';
import type { RunTally } from '../shared/types';
import type { makeStreamingMachine, StreamingInput } from './streaming.machine';

// ── Context ────────────────────────────────────────────────────────────
//
// Every payload from the state map sits here. Fields are populated as
// the actor enters the relevant state; the UI reads `value` + the
// matching context field to render banners (failed → error_message,
// cancelled.becauseUpstream → upstreamNodeId + upstreamRunId, etc.).

export interface NodeRunContext {
  nodeId: string;
  // Populated on entry to `queued` (RUN event). Identifies the
  // pipeline submission this node was queued under.
  jobId?: string;
  // Populated on first heartbeat from the polling service.
  runId?: string;
  // Failure payload — the error message and its traceback.
  error_message?: string;
  error_traceback?: string;
  // Cancellation cause payload (becauseUpstream branch only).
  upstreamNodeId?: string;
  upstreamRunId?: string;
  // The server's reason text (cancelled.unknownReason only); unset when
  // the cancelled row records no reason.
  cancelReason?: string;
  // Orphaned payload — pipeline-level stderr tail.
  pipelineStderrTail?: string;
  // Mid-run tally (running). The latest tally received from polling.
  tally?: RunTally;
  // Final tally (succeeded / completed_with_failures). Frozen at exit
  // from `running`.
  finalTally?: RunTally;
  // Cache hit payload.
  cacheKey?: string;
  originalRunId?: string;
  // Stale payload — what changed upstream that invalidated this node.
  dependencyChange?: string;
  // Cleared payload — the recorded reason the draft's results were
  // cleared, when the record gives one.
  clearedReason?: string;
}

// ── Restore ────────────────────────────────────────────────────────────
//
// An ended pipeline opened on the canvas puts each node straight into the
// end state its record gives, with no `running` phase. The outcome is the
// event `services.ts::runStatusToNodeState` maps the node's status to (the
// one mapper the poller uses), or CLEARED for a draft-mode step whose
// draft's results were cleared.

/** The end states a restore can put a node into, as the mapper names them. */
export type RestoredOutcome =
  | { type: 'RUN_OK'; tally: RunTally; error_message?: string }
  | { type: 'RUN_FAILED'; error_message: string; error_traceback?: string }
  | { type: 'UPSTREAM_FAILED'; upstreamNodeId?: string; upstreamRunId?: string }
  | { type: 'USER_STOP' }
  | { type: 'NOT_RUN' }
  | { type: 'INTERRUPTED' }
  | { type: 'ENGINE_FAILED' }
  | { type: 'CANCELLED'; cancelReason?: string }
  | { type: 'CACHE_HIT'; cacheKey: string; originalRunId?: string }
  | { type: 'CLEARED'; clearedReason?: string };

/**
 * One node's recorded end state: the outcome, the run the node keeps (by
 * the poller's rule), and the tally a watched node's heartbeat carries.
 */
export interface NodeRestore {
  outcome: RestoredOutcome;
  runId?: string;
  tally?: RunTally;
}

// ── Events ─────────────────────────────────────────────────────────────

export type NodeRunEvent =
  | { type: 'RUN'; jobId: string }
  | { type: 'HEARTBEAT'; runId: string; tally?: RunTally }
  | { type: 'TALLY'; tally: RunTally }
  // `error_message` is optional and only carried when the polling
  // bridge maps a backend `mixed` status (some samples failed) — used
  // to populate `completed_with_failures.context.error_message` so the
  // Inspector can render the failed-sample error string. The plain
  // succeeded path (`status: 'completed'`) leaves it undefined.
  | { type: 'RUN_OK'; tally: RunTally; error_message?: string }
  | { type: 'RUN_FAILED'; error_message: string; error_traceback?: string }
  // Every cancel event may carry `runId`: the node's newest run that
  // started, which the node keeps as its run. Absent when none started.
  | { type: 'UPSTREAM_FAILED'; upstreamNodeId?: string; upstreamRunId?: string; runId?: string }
  | { type: 'USER_STOP'; runId?: string }
  // The other reasons a cancelled status row carries. CANCELLED is a
  // reason the canvas does not know (`cancelReason` is the server's
  // text) or a row with no reason.
  | { type: 'NOT_RUN'; runId?: string }
  | { type: 'INTERRUPTED'; runId?: string }
  | { type: 'ENGINE_FAILED'; runId?: string }
  | { type: 'CANCELLED'; cancelReason?: string; runId?: string }
  | { type: 'ORPHAN_DETECTED'; pipelineStderrTail?: string }
  | { type: 'CACHE_HIT'; cacheKey: string; originalRunId?: string }
  | { type: 'STALE'; dependencyChange?: string }
  // The pipeline ended and its record holds nothing for this node: a
  // queued node goes back to `idle` (no mark).
  | { type: 'NO_RECORD' }
  // Restore-only: put an `idle` node straight into its recorded end state.
  | ({ type: 'RESTORE' } & NodeRestore)
  | { type: 'RESET' };

/** A guard true for a RESTORE whose outcome is `kind`. */
function restoresAs(kind: RestoredOutcome['type']) {
  return ({ event }: { event: NodeRunEvent }) =>
    event.type === 'RESTORE' && event.outcome.type === kind;
}

/** The RESTORE event a restore transition's action reads. */
function restoreEvent(event: NodeRunEvent): Extract<NodeRunEvent, { type: 'RESTORE' }> {
  return event as Extract<NodeRunEvent, { type: 'RESTORE' }>;
}

/** The RESTORE event's outcome, narrowed to `kind`. */
function outcomeOf<K extends RestoredOutcome['type']>(
  event: NodeRunEvent,
  kind: K,
): Extract<RestoredOutcome, { type: K }> | undefined {
  const o = restoreEvent(event).outcome;
  return o.type === kind ? (o as Extract<RestoredOutcome, { type: K }>) : undefined;
}

// ── Streaming child stub ───────────────────────────────────────────────
//
// The real `streamingActor` lives in `streaming.machine.ts`. We declare
// a no-op callback *slot* here; tests inject a callback stub via
// `.provide`, and `root.ts` injects the real streaming machine via
// `.provide`. xstate v5's setup actor map is structurally typed — the
// slot is replaced wholesale at provide time, and `.provide` accepts
// any logic assignable to the slot's declared type, so the slot is
// declared as `StreamingActorLogic`: a callback stub or the streaming
// machine. Invocation is scoped to `running`, so the child is torn down
// when the parent leaves that state.
//
// The InspectorPanel reads the streaming machine's snapshot via
// `nodeRunSnap.children.streaming`. Because the slot may statically be
// a callback, TypeScript can't see that the runtime value is a
// machine actor — consumers cast through `unknown` and call
// `getSnapshot().value` directly.

export type StreamingActorLogic =
  | CallbackActorLogic<EventObject, StreamingInput>
  | ReturnType<typeof makeStreamingMachine>;

const streamingActorSlot: StreamingActorLogic = fromCallback<EventObject, StreamingInput>(() => {
  return () => {};
});

// ── Machine factory ────────────────────────────────────────────────────
//
// `makeNodeRunMachine` returns a fresh machine each call so tests don't
// share invocation state. The factory accepts an initial nodeId so the
// parent (`pipelineRunActor`) can spawn one per canvas node.

export interface NodeRunInput {
  nodeId?: string;
}

export function makeNodeRunMachine(defaultNodeId: string = 'unknown') {
  return setup({
    types: {} as {
      context: NodeRunContext;
      events: NodeRunEvent;
      input: NodeRunInput;
    },
    actors: {
      streamingActor: streamingActorSlot,
    },
    // RESTORE's branches, one per recorded end state. Named so the
    // machine diagram tells the branches apart.
    guards: {
      restoresWithFailures: ({ event }) =>
        event.type === 'RESTORE' &&
        event.outcome.type === 'RUN_OK' &&
        (event.outcome.tally?.failed ?? 0) > 0,
      restoresSucceeded: restoresAs('RUN_OK'),
      restoresFailed: restoresAs('RUN_FAILED'),
      restoresUpstreamFailed: restoresAs('UPSTREAM_FAILED'),
      restoresUserStop: restoresAs('USER_STOP'),
      restoresNotRun: restoresAs('NOT_RUN'),
      restoresInterrupted: restoresAs('INTERRUPTED'),
      restoresEngineFailed: restoresAs('ENGINE_FAILED'),
      restoresCancelled: restoresAs('CANCELLED'),
      restoresCached: restoresAs('CACHE_HIT'),
      restoresCleared: restoresAs('CLEARED'),
    },
  }).createMachine({
    id: 'nodeRun',
    initial: 'idle',
    // Read nodeId from spawn input. The factory arg is the fallback only
    // for tests that instantiate the machine directly. Reading from the
    // factory arg here would freeze nodeId at machine-creation time
    // (one shared value across every spawned child), which shows in the
    // Stately Inspector as `Context: {nodeId: "unknown"}`.
    context: ({ input }) => ({ nodeId: input?.nodeId ?? defaultNodeId }),
    states: {
      idle: {
        on: {
          RUN: {
            target: 'queued',
            actions: assign({ jobId: ({ event }) => event.jobId }),
          },
          // Upstream may fail before this node even queues — e.g. the
          // user clicks Run and the first node fails before subsequent
          // nodes are queued by Snakemake.
          UPSTREAM_FAILED: {
            target: 'cancelled.becauseUpstream',
            actions: assign({
              upstreamNodeId: ({ event }) => event.upstreamNodeId,
              upstreamRunId: ({ event }) => event.upstreamRunId,
            }),
          },
          USER_STOP: { target: 'cancelled.becauseUser' },
          NOT_RUN: { target: 'cancelled.notRun' },
          INTERRUPTED: { target: 'cancelled.interrupted' },
          ENGINE_FAILED: { target: 'cancelled.engineFailed' },
          CANCELLED: {
            target: 'cancelled.unknownReason',
            actions: assign({ cancelReason: ({ event }) => event.cancelReason }),
          },
          STALE: {
            target: 'stale',
            actions: assign({
              dependencyChange: ({ event }) => event.dependencyChange,
            }),
          },
          CACHE_HIT: {
            target: 'cached',
            actions: assign({
              cacheKey: ({ event }) => event.cacheKey,
              originalRunId: ({ event }) => event.originalRunId,
            }),
          },
          // Restore-only: an ended pipeline opened on the canvas puts the
          // node straight into its recorded end state. The context it
          // keeps is what a watched node holds after the same answer: the
          // run and tally its heartbeat would carry, then the outcome's.
          RESTORE: [
            {
              guard: 'restoresWithFailures',
              target: 'completed_with_failures',
              actions: assign({
                runId: ({ event }) => restoreEvent(event).runId,
                tally: ({ event }) => restoreEvent(event).tally,
                finalTally: ({ event }) => outcomeOf(event, 'RUN_OK')?.tally,
                error_message: ({ event }) => outcomeOf(event, 'RUN_OK')?.error_message,
              }),
            },
            {
              guard: 'restoresSucceeded',
              target: 'succeeded',
              actions: assign({
                runId: ({ event }) => restoreEvent(event).runId,
                tally: ({ event }) => restoreEvent(event).tally,
                finalTally: ({ event }) => outcomeOf(event, 'RUN_OK')?.tally,
              }),
            },
            {
              guard: 'restoresFailed',
              target: 'failed',
              actions: assign({
                runId: ({ event }) => restoreEvent(event).runId,
                tally: ({ event }) => restoreEvent(event).tally,
                error_message: ({ event }) => outcomeOf(event, 'RUN_FAILED')?.error_message,
                error_traceback: ({ event }) => outcomeOf(event, 'RUN_FAILED')?.error_traceback,
              }),
            },
            // The `cancelled` entry keeps the event's run, as for a watched
            // cancel.
            {
              guard: 'restoresUpstreamFailed',
              target: 'cancelled.becauseUpstream',
              actions: assign({
                upstreamNodeId: ({ event }) => outcomeOf(event, 'UPSTREAM_FAILED')?.upstreamNodeId,
                upstreamRunId: ({ event }) => outcomeOf(event, 'UPSTREAM_FAILED')?.upstreamRunId,
              }),
            },
            { guard: 'restoresUserStop', target: 'cancelled.becauseUser' },
            { guard: 'restoresNotRun', target: 'cancelled.notRun' },
            { guard: 'restoresInterrupted', target: 'cancelled.interrupted' },
            { guard: 'restoresEngineFailed', target: 'cancelled.engineFailed' },
            {
              guard: 'restoresCancelled',
              target: 'cancelled.unknownReason',
              actions: assign({
                cancelReason: ({ event }) => outcomeOf(event, 'CANCELLED')?.cancelReason,
              }),
            },
            {
              guard: 'restoresCached',
              target: 'cached',
              actions: assign({
                cacheKey: ({ event }) => outcomeOf(event, 'CACHE_HIT')?.cacheKey,
                originalRunId: ({ event }) => outcomeOf(event, 'CACHE_HIT')?.originalRunId,
              }),
            },
            {
              guard: 'restoresCleared',
              target: 'cleared',
              actions: assign({
                clearedReason: ({ event }) => outcomeOf(event, 'CLEARED')?.clearedReason,
              }),
            },
          ],
        },
      },

      queued: {
        on: {
          HEARTBEAT: {
            target: 'running',
            actions: assign({
              runId: ({ event }) => event.runId,
              tally: ({ event, context }) => event.tally ?? context.tally,
            }),
          },
          // Upstream can fail before this node ever receives a heartbeat.
          UPSTREAM_FAILED: {
            target: 'cancelled.becauseUpstream',
            actions: assign({
              upstreamNodeId: ({ event }) => event.upstreamNodeId,
              upstreamRunId: ({ event }) => event.upstreamRunId,
            }),
          },
          USER_STOP: { target: 'cancelled.becauseUser' },
          NOT_RUN: { target: 'cancelled.notRun' },
          INTERRUPTED: { target: 'cancelled.interrupted' },
          ENGINE_FAILED: { target: 'cancelled.engineFailed' },
          CANCELLED: {
            target: 'cancelled.unknownReason',
            actions: assign({ cancelReason: ({ event }) => event.cancelReason }),
          },
          CACHE_HIT: {
            target: 'cached',
            actions: assign({
              cacheKey: ({ event }) => event.cacheKey,
              originalRunId: ({ event }) => event.originalRunId,
            }),
          },
          // The pipeline ended and its record holds nothing for this node:
          // it never ran, and nothing says why. It shows no mark.
          NO_RECORD: { target: 'idle' },
        },
      },

      running: {
        // Spawning the streaming child is scoped to this state — leaving
        // `running` (to terminal/cancelled/orphaned) tears it down. The
        // streaming machine consumes `runId` from input and auto-connects;
        // InspectorPanel reads its snapshot via `parentSnap.children.streaming`.
        invoke: {
          id: 'streaming',
          src: 'streamingActor',
          input: ({ context }) => ({
            runId: context.runId ?? '',
            fullMode: false,
          }),
        },
        on: {
          TALLY: {
            actions: assign({ tally: ({ event }) => event.tally }),
          },
          HEARTBEAT: {
            // Late heartbeats just refresh tally; runId is already pinned.
            actions: assign({
              tally: ({ event, context }) => event.tally ?? context.tally,
            }),
          },
          RUN_OK: [
            {
              target: 'completed_with_failures',
              guard: ({ event }) => (event.tally?.failed ?? 0) > 0,
              actions: assign({
                finalTally: ({ event }) => event.tally,
                error_message: ({ event }) => event.error_message,
              }),
            },
            {
              target: 'succeeded',
              actions: assign({ finalTally: ({ event }) => event.tally }),
            },
          ],
          RUN_FAILED: {
            target: 'failed',
            actions: assign({
              error_message: ({ event }) => event.error_message,
              error_traceback: ({ event }) => event.error_traceback,
            }),
          },
          UPSTREAM_FAILED: {
            target: 'cancelled.becauseUpstream',
            actions: assign({
              upstreamNodeId: ({ event }) => event.upstreamNodeId,
              upstreamRunId: ({ event }) => event.upstreamRunId,
            }),
          },
          USER_STOP: { target: 'cancelled.becauseUser' },
          NOT_RUN: { target: 'cancelled.notRun' },
          INTERRUPTED: { target: 'cancelled.interrupted' },
          ENGINE_FAILED: { target: 'cancelled.engineFailed' },
          CANCELLED: {
            target: 'cancelled.unknownReason',
            actions: assign({ cancelReason: ({ event }) => event.cancelReason }),
          },
          ORPHAN_DETECTED: {
            target: 'orphaned',
            actions: assign({
              pipelineStderrTail: ({ event }) => event.pipelineStderrTail,
            }),
          },
          // Defense-in-depth: if a HEARTBEAT slips through before the
          // cache-hit signal arrives, this still
          // routes the node to `cached` and tears down the spawned
          // streaming child via xstate v5 invoke exit semantics.
          CACHE_HIT: {
            target: 'cached',
            actions: assign({
              cacheKey: ({ event }) => event.cacheKey,
              originalRunId: ({ event }) => event.originalRunId,
            }),
          },
        },
      },

      succeeded: {
        type: 'final',
      },
      completed_with_failures: {
        type: 'final',
      },
      failed: {
        type: 'final',
      },
      cancelled: {
        // xstate v5 requires `initial` on every compound state, even
        // if every transition targets a specific substate explicitly
        // (no path enters bare `cancelled`). The default names no
        // reason: only USER_STOP reads as the user's stop.
        initial: 'unknownReason',
        // The cancel event names the node's newest run that started; the
        // node keeps it as its run, so its output can be shown. An event
        // that names none leaves the run the node already had.
        entry: assign({
          runId: ({ event, context }) =>
            event.type !== 'HEARTBEAT' && 'runId' in event && event.runId
              ? event.runId
              : context.runId,
        }),
        states: {
          becauseUpstream: { type: 'final' },
          becauseUser: { type: 'final' },
          // The pipeline ended before the node started.
          notRun: { type: 'final' },
          // The server stopped before the node started.
          interrupted: { type: 'final' },
          // The engine failed before the node ran.
          engineFailed: { type: 'final' },
          // A reason the canvas does not know, kept in `cancelReason`,
          // or a row that records none.
          unknownReason: { type: 'final' },
        },
      },
      orphaned: {
        type: 'final',
      },
      // The node's outcome when nothing later arrives, but not final: the
      // server marks a cache hit as soon as the rows a node has so far are
      // all completed, so a node with several samples can read cached
      // before its other samples have rows. A later running, failed or
      // cancelled answer is taken, as `queued` takes it. No log stream is
      // opened here: there is none for a reused run.
      cached: {
        on: {
          HEARTBEAT: {
            target: 'running',
            actions: assign({
              runId: ({ event }) => event.runId,
              tally: ({ event, context }) => event.tally ?? context.tally,
            }),
          },
          RUN_FAILED: {
            target: 'failed',
            actions: assign({
              error_message: ({ event }) => event.error_message,
              error_traceback: ({ event }) => event.error_traceback,
            }),
          },
          UPSTREAM_FAILED: {
            target: 'cancelled.becauseUpstream',
            actions: assign({
              upstreamNodeId: ({ event }) => event.upstreamNodeId,
              upstreamRunId: ({ event }) => event.upstreamRunId,
            }),
          },
          USER_STOP: { target: 'cancelled.becauseUser' },
          NOT_RUN: { target: 'cancelled.notRun' },
          INTERRUPTED: { target: 'cancelled.interrupted' },
          ENGINE_FAILED: { target: 'cancelled.engineFailed' },
          CANCELLED: {
            target: 'cancelled.unknownReason',
            actions: assign({ cancelReason: ({ event }) => event.cancelReason }),
          },
        },
      },
      stale: {
        type: 'final',
      },
      // Restore-only: a draft-mode step whose draft's results were cleared
      // after the pipeline ran. `clearedReason` holds the recorded reason.
      cleared: {
        type: 'final',
      },
    },
  });
}

export type NodeRunActor = ActorRefFrom<ReturnType<typeof makeNodeRunMachine>>;
