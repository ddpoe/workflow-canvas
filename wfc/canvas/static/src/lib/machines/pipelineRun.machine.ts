/**
 * Top-level pipeline run machine.
 *
 *   idle → preflight → submitting → polling → done
 *   idle | done | polling → polling            (ATTACH: watch a running pipeline)
 *   idle | done → done                         (RESTORE: show an ended pipeline)
 *
 * Owns the Run button, spawns one `nodeRunActor` per canvas node, and
 * dispatches typed events received from the polling service into the
 * right child. The `RUN_CLICKED` event only has a transition out of
 * `idle`, which gives us free double-click protection (the second
 * click is silently dropped — visible in the Stately Inspector as a
 * rejected event).
 *
 * `ATTACH` puts the canvas on a pipeline that is already running (History's
 * "Watch in canvas"): it spawns the node actors as preflight does, moves
 * them to `queued` with the pipeline's id, and goes straight to `polling`,
 * skipping preflight and submit. The poller's first tick then drives each
 * node to the state the status route reports. From `polling` it is a
 * switch: the current run's node actors and poller are stopped (the run
 * itself keeps running; nothing is cancelled) and the new one is watched.
 *
 * `RESTORE` shows a pipeline that has ended as it ended: it spawns the node
 * actors as ATTACH does, puts each straight into its recorded end state and
 * lands in `done`. No poller starts, no node passes through `running`, and
 * no log stream opens. From `done` the canvas behaves as after a watched
 * run: Run starts a new one, Clear resets.
 *
 * Backend integration lives in `services.ts`:
 *   - `submitPipeline` (fromPromise: validate + run)
 *   - `pollNodeStatus` (fromCallback: emits typed NODE_* events)
 */
import {
  setup,
  assign,
  enqueueActions,
  fromCallback,
  fromPromise,
  type ActorRefFrom,
  type EventObject,
} from 'xstate';
import {
  makeNodeRunMachine,
  type NodeRestore,
  type NodeRunActor,
  type StreamingActorLogic,
} from './nodeRun.machine';
import type { RunTally, PipelineError, PipelineErrorItem, PipelineJSON, RefusalPart } from '../shared/types';
import type { SubmitInput, SubmitOutput, PollInput } from './services';
import type { StreamingInput } from './streaming.machine';

/**
 * One banner line from a submit error's `items`: a refusal with its nodes
 * and canvas words stays one, anything else becomes its text.
 *
 * Args:
 *     item: One entry of the error's `items`.
 *
 * Returns:
 *     The banner line.
 */
function toErrorItem(item: unknown): PipelineErrorItem {
  if (item && typeof item === 'object' && typeof (item as { message?: unknown }).message === 'string') {
    const { message, nodeId, otherNodeId, messageParts } = item as {
      message: string; nodeId?: unknown; otherNodeId?: unknown; messageParts?: unknown;
    };
    return {
      message,
      nodeId: typeof nodeId === 'string' ? nodeId : null,
      otherNodeId: typeof otherNodeId === 'string' ? otherNodeId : null,
      messageParts: Array.isArray(messageParts) ? (messageParts as RefusalPart[]) : [],
    };
  }
  return String(item);
}

// ── Input / Context ────────────────────────────────────────────────────

export interface PipelineNodeRef {
  id: string;
  // System nodes (input_selector, run_reference) have no per-node
  // lifecycle — the backend never emits HEARTBEAT/RUN_OK for them.
  // Spawning a nodeRunActor for one would strand it in `queued` forever.
  type?: string;
}

// Pipeline shape carried on RUN_CLICKED. Mirrors `PipelineJSON` enough
// for the actor to spawn one child per node and pass the full payload
// to `submitPipeline`. Untyped tail so callers can include
// validate-time fields without fighting the type system.
export type PipelinePayload = {
  nodes: PipelineNodeRef[];
  [k: string]: unknown;
};

export interface PipelineRunInput {
  pipeline: PipelinePayload;
}

export interface PipelineRunContext {
  pipeline: PipelinePayload;
  jobId: string | null;
  pipelineError: PipelineError | null;
  // Spawned per-node children, keyed by nodeId. Components subscribe
  // to these directly (CustomNode, InspectorPanel).
  nodeRefs: Record<string, NodeRunActor>;
  // Bumped on each entry to `preflight`. Suffixed onto child IDs so
  // multiple runs in one session show as distinct actors in the Stately
  // Inspector instead of all collapsing under `node:foo`.
  runCount: number;
}

// ── Events ─────────────────────────────────────────────────────────────
//
// Two "shapes" of events:
//
//   1. UI events (RUN_CLICKED, USER_STOP, RESET) — sent by Toolbar etc.
//   2. NODE_* events from the polling service — fanned out to children.

export type PipelineRunEvent =
  | { type: 'RUN_CLICKED'; pipeline?: PipelinePayload }
  // Watch a pipeline that is already running: `jobId` is its pipeline id,
  // `pipeline` the document loaded onto the canvas for it.
  | { type: 'ATTACH'; jobId: string; pipeline: PipelinePayload }
  // Show an ended pipeline as it ended: `jobId` is its pipeline id,
  // `pipeline` the document loaded onto the canvas for it, `nodes` each
  // node's recorded end state (`services.ts::restoreNodeStates` over the
  // status route's answer). A node with none stays `idle`.
  | {
      type: 'RESTORE';
      jobId: string;
      pipeline: PipelinePayload;
      nodes: Record<string, NodeRestore>;
    }
  | { type: 'USER_STOP' }
  | { type: 'RESET' }
  | { type: 'PIPELINE_ERROR'; error: PipelineError }
  | { type: 'PIPELINE_DONE' }
  | {
      type: 'NODE_HEARTBEAT';
      nodeId: string;
      runId: string;
      tally?: RunTally;
    }
  | { type: 'NODE_TALLY'; nodeId: string; tally: RunTally }
  // `error_message` only set when the polling bridge maps a `mixed`
  // backend status (some samples failed). Forwarded to the child so
  // `completed_with_failures.context.error_message` is populated.
  | {
      type: 'NODE_RUN_OK';
      nodeId: string;
      tally: RunTally;
      error_message?: string;
    }
  | {
      type: 'NODE_RUN_FAILED';
      nodeId: string;
      runId: string;
      error_message: string;
      error_traceback?: string;
    }
  | {
      type: 'NODE_UPSTREAM_FAILED';
      nodeId: string;
      upstreamNodeId?: string;
      upstreamRunId?: string;
      runId?: string;
    }
  // `runId` on a cancel event is the node's newest run that started.
  | { type: 'NODE_USER_STOP'; nodeId: string; runId?: string }
  | { type: 'NODE_NOT_RUN'; nodeId: string; runId?: string }
  | { type: 'NODE_INTERRUPTED'; nodeId: string; runId?: string }
  | { type: 'NODE_ENGINE_FAILED'; nodeId: string; runId?: string }
  | { type: 'NODE_CANCELLED'; nodeId: string; cancelReason?: string; runId?: string }
  | {
      type: 'NODE_ORPHAN_DETECTED';
      nodeId: string;
      pipelineStderrTail?: string;
    }
  | {
      type: 'NODE_CACHE_HIT';
      nodeId: string;
      cacheKey: string;
      originalRunId?: string;
    }
  | { type: 'NODE_STALE'; nodeId: string; dependencyChange?: string }
  // The pipeline ended with no record of the node.
  | { type: 'NODE_NO_RECORD'; nodeId: string };

// ── Service slots ──────────────────────────────────────────────────────
//
// Real implementations live in `services.ts`. Tests provide stubs that
// resolve immediately or are driven by a sendBack handle.

const submitPipelineSlot = fromPromise<SubmitOutput, SubmitInput>(async () => ({
  jobId: 'unset',
}));

const pollNodeStatusSlot = fromCallback<EventObject, PollInput>(() => () => {});

// `streamingActor` slot — the spawned `nodeRunActor` invokes this
// inside its `running` state. We forward the slot here so `.provide`
// at this level cascades to children created via `spawnChild`.
const streamingActorSlot: StreamingActorLogic = fromCallback<EventObject, StreamingInput>(
  () => () => {},
);

// `awaitAllCommitted` slot — the preflight state invokes this to fan
// COMMIT out to every registered paramEditorActor / variantActor and
// await the aggregator's `allCommitted` final-shaped state. Real
// implementation lives in `root.ts` (wraps the singleton aggregator
// + a Promise that resolves on transition). Default is a no-op so
// tests don't need a stub when they don't care about the gate.
const awaitAllCommittedSlot = fromPromise<void, unknown>(async () => {});

// ── Machine ────────────────────────────────────────────────────────────

// ATTACH's actions, in order: stop the current children, take on the
// watched pipeline's id and document, spawn its node actors as preflight
// does, and queue them under its id. No preflight, no submit.
const ATTACH_ACTIONS = [
  { type: 'detachNodeActors' },
  { type: 'adoptAttachedPipeline' },
  { type: 'bumpRunCount' },
  { type: 'spawnNodeActors' },
  { type: 'queueNodeActors' },
] as const;

// RESTORE's actions, in order: stop the current children, take on the
// ended pipeline's id and document, spawn its node actors as ATTACH does,
// and put each straight into its recorded end state. No poller, no
// `running` phase, no log stream.
const RESTORE_ACTIONS = [
  { type: 'detachNodeActors' },
  { type: 'adoptRestoredPipeline' },
  { type: 'bumpRunCount' },
  { type: 'spawnNodeActors' },
  { type: 'restoreNodeActors' },
] as const;

export function makePipelineRunMachine() {
  return setup({
    types: {} as {
      context: PipelineRunContext;
      events: PipelineRunEvent;
      input: PipelineRunInput;
    },
    actors: {
      submitPipeline: submitPipelineSlot,
      pollNodeStatus: pollNodeStatusSlot,
      streamingActor: streamingActorSlot,
      // Re-declared so spawnChild can resolve it. The factory is the
      // src; .provide cascades the streamingActor override to children.
      nodeRunActor: makeNodeRunMachine(),
      awaitAllCommitted: awaitAllCommittedSlot,
    },
    actions: {
      bumpRunCount: assign({
        runCount: ({ context }) => context.runCount + 1,
      }),
      // Spawn a per-node actor for every canvas node of `context.pipeline`.
      // Used by preflight (a new run) and by ATTACH (watching a running
      // one), so both start from the same children.
      spawnNodeActors: assign({
        nodeRefs: ({ context, spawn }) => {
          // Replaces the refs. Dropping a ref does not stop its actor:
          // every caller runs `detachNodeActors` first, which stops the
          // prior children through the parent. Calling `.stop()` here on
          // a non-root spawned actor throws ("A non-root actor cannot be
          // stopped directly") and would abort this entry action.
          const next: Record<string, NodeRunActor> = {};
          for (const n of context.pipeline.nodes) {
            // System nodes (input_selector, run_reference) get no
            // lifecycle actor — they have no backend run, so the
            // actor would never leave `queued`.
            if (n.type !== undefined && n.type !== 'method') continue;
            const child = spawn('nodeRunActor', {
              id: `node:${n.id}#${context.runCount}`,
              input: { nodeId: n.id },
            }) as unknown as NodeRunActor;
            next[n.id] = child;
          }
          return next;
        },
      }),
      // Move every spawned child out of `idle` into `queued` with the
      // pipeline's id, so the poller's HEARTBEAT/RUN_OK/RUN_FAILED land.
      queueNodeActors: ({ context }) => {
        const jobId = context.jobId;
        if (!jobId) return;
        for (const ref of Object.values(context.nodeRefs)) {
          ref.send({ type: 'RUN', jobId });
        }
      },
      // Stop the current run's node actors (and so their log streams)
      // through the parent. The pipeline itself is not cancelled: no
      // request is sent, and it stays reachable from History.
      detachNodeActors: enqueueActions(({ context, enqueue }) => {
        for (const ref of Object.values(context.nodeRefs)) {
          enqueue.stopChild(ref);
        }
      }),
      adoptAttachedPipeline: assign(({ event }) => {
        const e = event as Extract<PipelineRunEvent, { type: 'ATTACH' }>;
        return {
          pipeline: e.pipeline,
          jobId: e.jobId,
          pipelineError: null,
          nodeRefs: {},
        };
      }),
      adoptRestoredPipeline: assign(({ event }) => {
        const e = event as Extract<PipelineRunEvent, { type: 'RESTORE' }>;
        return {
          pipeline: e.pipeline,
          jobId: e.jobId,
          pipelineError: null,
          nodeRefs: {},
        };
      }),
      // Put every spawned child straight into its recorded end state. A
      // node the record holds nothing for gets no event and stays `idle`.
      restoreNodeActors: ({ context, event }) => {
        const e = event as Extract<PipelineRunEvent, { type: 'RESTORE' }>;
        for (const [nodeId, ref] of Object.entries(context.nodeRefs)) {
          const restore = e.nodes[nodeId];
          if (restore) ref.send({ type: 'RESTORE', ...restore });
        }
      },
      forwardToNode: ({ context, event }) => {
        // Pure dispatch helper — translates polling events into the
        // child's event shape and sends. Children that have already
        // moved to a terminal state silently drop unknown transitions.
        const e = event as PipelineRunEvent;
        const nodeId = (e as { nodeId?: string }).nodeId;
        if (!nodeId) return;
        const child = context.nodeRefs[nodeId];
        if (!child) return;
        switch (e.type) {
          case 'NODE_HEARTBEAT':
            child.send({ type: 'HEARTBEAT', runId: e.runId, tally: e.tally });
            break;
          case 'NODE_TALLY':
            child.send({ type: 'TALLY', tally: e.tally });
            break;
          case 'NODE_RUN_OK':
            child.send({
              type: 'RUN_OK',
              tally: e.tally,
              error_message: e.error_message,
            });
            break;
          case 'NODE_RUN_FAILED':
            child.send({
              type: 'RUN_FAILED',
              error_message: e.error_message,
              error_traceback: e.error_traceback,
            });
            break;
          // Each cancel event passes on the node's newest started run.
          case 'NODE_UPSTREAM_FAILED':
            child.send({
              type: 'UPSTREAM_FAILED',
              upstreamNodeId: e.upstreamNodeId,
              upstreamRunId: e.upstreamRunId,
              runId: e.runId,
            });
            break;
          case 'NODE_USER_STOP':
            child.send({ type: 'USER_STOP', runId: e.runId });
            break;
          case 'NODE_NOT_RUN':
            child.send({ type: 'NOT_RUN', runId: e.runId });
            break;
          case 'NODE_INTERRUPTED':
            child.send({ type: 'INTERRUPTED', runId: e.runId });
            break;
          case 'NODE_ENGINE_FAILED':
            child.send({ type: 'ENGINE_FAILED', runId: e.runId });
            break;
          case 'NODE_CANCELLED':
            child.send({ type: 'CANCELLED', cancelReason: e.cancelReason, runId: e.runId });
            break;
          case 'NODE_ORPHAN_DETECTED':
            child.send({
              type: 'ORPHAN_DETECTED',
              pipelineStderrTail: e.pipelineStderrTail,
            });
            break;
          case 'NODE_CACHE_HIT':
            child.send({
              type: 'CACHE_HIT',
              cacheKey: e.cacheKey,
              originalRunId: e.originalRunId,
            });
            break;
          case 'NODE_STALE':
            child.send({
              type: 'STALE',
              dependencyChange: e.dependencyChange,
            });
            break;
          case 'NODE_NO_RECORD':
            child.send({ type: 'NO_RECORD' });
            break;
        }
      },
    },
  }).createMachine({
    id: 'pipelineRun',
    initial: 'idle',
    context: ({ input }) => ({
      pipeline: input?.pipeline ?? { nodes: [] },
      jobId: null,
      pipelineError: null,
      nodeRefs: {},
      runCount: 0,
    }),
    on: {
      // RESET tears down children and goes back to idle. Used when the
      // user clicks Clear or imports a new pipeline.
      RESET: {
        target: '.idle',
        actions: [
          // Stop the node actors (and so their log streams) through the
          // parent: dropping a spawned child from context does not stop
          // it, and `.stop()` on a non-root actor throws. No cancel
          // request is sent; a running pipeline stays reachable.
          { type: 'detachNodeActors' },
          assign({
            jobId: () => null,
            pipelineError: () => null,
            nodeRefs: () => ({}),
          }),
        ],
      },
      // Top-level USER_STOP so a click during preflight/submitting (the
      // sub-second window before polling starts) reaches `done` instead
      // of being silently dropped. The Toolbar only renders Stop while
      // `runState.running` is true, so USER_STOP from idle/done is not
      // a real path — the harmless self-transition costs nothing.
      USER_STOP: {
        target: '.done',
        actions: ({ context }) => {
          for (const ref of Object.values(context.nodeRefs)) {
            // A node that reused a run has nothing to stop: it stays
            // cached. Only the status route's own cancelled answer moves it.
            if (ref.getSnapshot().value === 'cached') continue;
            ref.send({ type: 'USER_STOP' });
          }
        },
      },
    },
    states: {
      idle: {
        on: {
          RUN_CLICKED: {
            target: 'preflight',
            actions: assign({
              pipeline: ({ context, event }) =>
                event.pipeline ?? context.pipeline,
            }),
          },
          ATTACH: { target: 'polling', actions: [...ATTACH_ACTIONS] },
          RESTORE: { target: 'done', actions: [...RESTORE_ACTIONS] },
        },
      },

      preflight: {
        // Spawn a per-node actor for every canvas node, then await the
        // param-editor aggregator's `allCommitted` transition: the
        // pipelineRunActor stays in `preflight` until every editing
        // paramEditor / variant child has reached a settled state. The
        // previous run's node actors are stopped first, as ATTACH does.
        entry: [{ type: 'detachNodeActors' }, { type: 'bumpRunCount' }, { type: 'spawnNodeActors' }],
        invoke: {
          id: 'awaitCommit',
          src: 'awaitAllCommitted',
          onDone: { target: 'submitting' },
          // If the aggregator stub rejects (shouldn't happen — the real
          // one resolves via subscription), fall through to submitting
          // anyway. The rest of preflight is structural; the worst case
          // is a row submits with a stale value. Log a diagnostic so a
          // rejected await leaves a trace (matches the console.warn
          // convention used elsewhere — historyApi.ts).
          onError: {
            target: 'submitting',
            actions: ({ event }) => {
              const err = (event as { error?: unknown }).error;
              // eslint-disable-next-line no-console
              console.warn(
                '[pipelineRun] preflight awaitAllCommitted rejected; ' +
                  'falling through to submitting with possibly-stale ' +
                  'param values:',
                err,
              );
            },
          },
        },
      },

      submitting: {
        invoke: {
          id: 'submit',
          src: 'submitPipeline',
          // `PipelinePayload` is the loose shape the machine carries; every
          // production sender (dispatchRun, dispatchAttach) passes a full
          // `PipelineJSON`, which `submitPipeline` takes.
          input: ({ context }) => ({ pipeline: context.pipeline as PipelineJSON }),
          onDone: {
            target: 'polling',
            actions: [
              assign({
                jobId: ({ event }) => event.output.jobId,
              }),
              // Move every spawned child out of `idle` into `queued` by
              // sending RUN with the resolved jobId. Without this, the
              // children stay in `idle` for the entire run — `idle` does
              // not handle HEARTBEAT/RUN_OK/RUN_FAILED/TALLY, so polling
              // events would silently drop. The single-source bridge in
              // `root.ts` writes `data.runStatus` from the actor's value;
              // moving children to `queued` is what makes the bridge
              // surface real lifecycle states (pending/running/etc.)
              // instead of a permanent `idle`.
              { type: 'queueNodeActors' },
            ],
          },
          onError: {
            target: 'idle',
            actions: assign({
              pipelineError: ({ event }) => {
                // SubmitError (services.ts) carries a populated `.message`
                // — preserve it verbatim so the pipeline-error-banner
                // shows the validate error string instead of the
                // `[object Object]` produced by `String(err)` on a plain
                // object.
                const err = (event as { error?: unknown }).error;
                const message =
                  err && typeof err === 'object' && 'message' in err &&
                  typeof (err as { message: unknown }).message === 'string'
                    ? (err as { message: string }).message
                    : String(err ?? 'submit failed');
                // Preserve the kind/hint from a run-readiness rejection
                // so the card renders the Docker/git affordance; fall back to
                // 'unknown' for plain submit/validate errors.
                const eo = (err && typeof err === 'object') ? err as Record<string, unknown> : {};
                const kind = typeof eo.kind === 'string' ? eo.kind : 'unknown';
                const hint = typeof eo.hint === 'string' ? eo.hint : undefined;
                // A refusal the server listed entry by entry keeps its
                // lines, each with the node it names, so the banner bullets
                // them under the header.
                const items = Array.isArray(eo.items) ? eo.items.map(toErrorItem) : undefined;
                return items ? { message, kind, hint, items } : { message, kind, hint };
              },
            }),
          },
        },
      },

      polling: {
        invoke: {
          id: 'poll',
          src: 'pollNodeStatus',
          input: ({ context }) => ({
            jobId: context.jobId,
            nodeIds: context.pipeline.nodes.map(n => n.id),
          }),
        },
        on: {
          NODE_HEARTBEAT: { actions: { type: 'forwardToNode' } },
          NODE_TALLY: { actions: { type: 'forwardToNode' } },
          NODE_RUN_OK: { actions: { type: 'forwardToNode' } },
          NODE_RUN_FAILED: { actions: { type: 'forwardToNode' } },
          NODE_UPSTREAM_FAILED: { actions: { type: 'forwardToNode' } },
          NODE_USER_STOP: { actions: { type: 'forwardToNode' } },
          NODE_NOT_RUN: { actions: { type: 'forwardToNode' } },
          NODE_INTERRUPTED: { actions: { type: 'forwardToNode' } },
          NODE_ENGINE_FAILED: { actions: { type: 'forwardToNode' } },
          NODE_CANCELLED: { actions: { type: 'forwardToNode' } },
          NODE_ORPHAN_DETECTED: { actions: { type: 'forwardToNode' } },
          NODE_CACHE_HIT: { actions: { type: 'forwardToNode' } },
          NODE_STALE: { actions: { type: 'forwardToNode' } },
          NODE_NO_RECORD: { actions: { type: 'forwardToNode' } },
          PIPELINE_ERROR: {
            actions: assign({
              pipelineError: ({ event }) => event.error,
            }),
          },
          PIPELINE_DONE: { target: 'done' },
          // USER_STOP is handled at top-level — see machine-level `on:`.
          // A switch to another running pipeline: re-entering `polling`
          // stops the current poller and starts one for the new id. The
          // caller has already asked the user; the current pipeline keeps
          // running.
          ATTACH: { target: 'polling', reenter: true, actions: [...ATTACH_ACTIONS] },
        },
      },

      done: {
        on: {
          RUN_CLICKED: {
            target: 'preflight',
            actions: assign({
              pipeline: ({ context, event }) =>
                event.pipeline ?? context.pipeline,
            }),
          },
          ATTACH: { target: 'polling', actions: [...ATTACH_ACTIONS] },
          RESTORE: { target: 'done', actions: [...RESTORE_ACTIONS] },
        },
      },
    },
  });
}

export type PipelineRunActor = ActorRefFrom<ReturnType<typeof makePipelineRunMachine>>;
