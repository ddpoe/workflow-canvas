/**
 * Backend-wiring services for the actor tree.
 *
 * Three invokables, all xstate v5 actor logic:
 *
 *   - `submitPipeline`  — `fromPromise`. Wraps `/api/workflow/validate`
 *                          + `/api/workflow/run`. Returns `{ jobId }`.
 *   - `pollNodeStatus`  — `fromCallback`.
 *                          Polls `/api/workflow/status/:jobId` once a second,
 *                          translates per-node `Run.status` into typed
 *                          NODE_* events fed into the parent
 *                          `pipelineRunActor`, and POSTs `/api/wfc/refresh`
 *                          on terminal status.
 *   - `subscribeSSE`    — `fromCallback`. Wraps `EventSource` against
 *                          `/api/wfc/run/:runId/stream-logs`. Forwards
 *                          typed SSE_LINE / SSE_TERMINAL / SSE_ERROR
 *                          events to its parent `streamingActor`.
 *
 * Beside them, the plain request wrappers this unit's components call
 * directly — `validatePipeline` and `cancelJob`, with the `ValidateResult`
 * the first answers with — and `runStatusToNodeState`, the explicit
 * single-source mapping from backend `Run.status` strings to the
 * richer-than-backend nodeRunActor state.
 */
import { fromCallback, fromPromise } from 'xstate';
import { get } from 'svelte/store';
import { nodes } from '../builder/stores';
import type { PipelineJSON, RunTally, PipelineError, PipelineErrorItem, RunStatus } from '../shared/types';
import { refusalLine, refusalsByNode, showRefusals, type NodeRefusal } from '../builder/nodeRefusals';
import type { components } from '../types/api';
import { isRefusal } from '../shared/refusal';
import type { NodeRestore, RestoredOutcome } from './nodeRun.machine';

// ── Types ──────────────────────────────────────────────────────────────

export interface SubmitInput {
  pipeline: PipelineJSON;
}
export interface SubmitOutput {
  jobId: string;
}
export interface SubmitError {
  message: string;
  /**
   * The server's refusals, one per entry it sent, under `message` as their
   * header: the pipeline-error banner lists them as bullets. Absent for a
   * single-message error.
   */
  items?: PipelineErrorItem[];
  validationErrors?: string[];
  status?: number;
  // Run-readiness rejections carry a kind-tagged payload so the
  // pipeline-error card can render a Docker/git readiness affordance.
  kind?: string;
  hint?: string;
}

// Per-node state shape returned by `/api/workflow/status`. It is the
// generated `NodeRunState` component, so
// renaming/removing a field in `wfc/canvas/routes/runs.py::NodeRunState`
// surfaces as a TS compile error here.  `tally` from openapi-typescript
// is `{ [k: string]: number } | null`, but the rest of the codebase
// uses the richer `RunTally` shape — we narrow at the boundary.
type ApiNodeRunState = components['schemas']['NodeRunState'];
export type BackendNodeState = Omit<ApiNodeRunState, 'tally'> & {
  tally?: RunTally | null;
};

// ── validate / cancel ──────────────────────────────────────────────────

/**
 * The verdict `/api/workflow/validate` answers with (the route's
 * `ValidateResponse`): `errors` holds each refusal's words, and `refusals`
 * the same refusals one by one, each with the node it names.
 */
export type ValidateResult = Partial<components['schemas']['ValidateResponse']> & { valid: boolean };

/**
 * The banner lines for a refused verdict: one per refusal, carrying the node
 * it names.
 *
 * Args:
 *     result: The validate route's verdict.
 *
 * Returns:
 *     One banner item per refusal, in the server's order.
 */
export function verdictItems(result: ValidateResult): PipelineErrorItem[] {
  return (result.refusals ?? []).map(refusalLine);
}

/**
 * Validate a compiled pipeline document.
 *
 * The response is not status-checked — both callers read the body straight off
 * a resolved response and each keeps its own handling of a failure: the submit
 * pre-flight below swallows a dead endpoint and falls through to run, while the
 * Toolbar's Validate button writes a `PipelineError`.
 *
 * Args:
 *     pipeline: The compiled document to validate.
 *
 * Returns:
 *     The verdict and its error list.
 */
export async function validatePipeline(pipeline: PipelineJSON): Promise<ValidateResult> {
  const resp = await fetch('/api/workflow/validate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(pipeline),
  });
  return resp.json();
}

/**
 * Ask the backend to cancel a running job.
 *
 * The rejection is the caller's: the warning logged when the POST fails names
 * the caller, so the promise is returned rather than swallowed here.
 *
 * Args:
 *     jobId: The job to cancel.
 *
 * Returns:
 *     The in-flight POST.
 */
export function cancelJob(jobId: string): Promise<Response> {
  return fetch(`/api/workflow/cancel/${encodeURIComponent(jobId)}`, {
    method: 'POST',
  });
}

// ── submitPipeline ─────────────────────────────────────────────────────

export const submitPipeline = fromPromise<SubmitOutput, SubmitInput>(
  async ({ input }) => {
    const { pipeline } = input;
    // Validation comes first.
    try {
      const vResult = await validatePipeline(pipeline);
      if (!vResult.valid) {
        // A refusal naming a node shows on it and in the Inspector.
        showRefusals(refusalsByNode(vResult.refusals ?? []));
        // The banner lists each refusal under the header, as Validate does.
        const err: SubmitError = {
          message: 'Cannot run — validation errors:',
          items: verdictItems(vResult),
          validationErrors: vResult.errors ?? [],
        };
        throw err;
      }
    } catch (err) {
      // If the validate endpoint is unavailable, fall through to run.
      // A real validation failure was already thrown above.
      if ((err as SubmitError).validationErrors !== undefined) throw err;
    }

    // Single-source invariant: the per-node `data.runStatus` field is
    // a denormalized view of the spawned `nodeRunActor`'s state, written
    // exclusively by the bridge in `root.ts::bridgeChildSnapshots`.
    // The pipeline machine sends `RUN` to every spawned child on
    // `submitting.onDone`, which transitions them `idle → queued`; the
    // bridge then maps `queued → 'pending'` for the CustomNode CSS
    // class. No direct write here.

    // keep_going comes from the first fan-out input_selector node
    // (default true). Read once at submit.
    let keepGoing = false;
    for (const n of get(nodes)) {
      if (n.data.nodeType !== 'input_selector') continue;
      const fanOut = (n.data.fanMode ?? 'out') === 'out';
      if (fanOut) {
        keepGoing = n.data.keepGoing ?? true;
        break;
      }
    }
    const body = { ...pipeline, keep_going: keepGoing };

    const resp = await fetch('/api/workflow/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const result = await resp.json();
    if (!resp.ok) {
      // Every refusal is the one shape {kind, message, reasons, hint}.
      // Keep the kind and hint so the pipeline-error card renders the
      // Docker/git readiness affordance.
      // A draft refusal lists each refusing node: each shows on its node,
      // and the banner lists each under a header.
      let refusalLines: PipelineErrorItem[] = [];
      if (isRefusal(result) && result.kind === 'draft_refused') {
        const refusals: NodeRefusal[] = (result as { refusals?: NodeRefusal[] }).refusals ?? [];
        showRefusals(refusalsByNode(refusals));
        refusalLines = refusals.map(refusalLine);
      }
      const err: SubmitError = isRefusal(result)
        ? {
            ...(refusalLines.length > 0
              ? { message: 'Cannot run — drafts refused:', items: refusalLines }
              : { message: result.message }),
            kind: result.kind,
            hint: result.hint ?? undefined,
            status: resp.status,
          }
        : { message: `Run request failed (HTTP ${resp.status})`, status: resp.status };
      throw err;
    }
    return { jobId: result.job_id };
  },
);

// ── Run.status → nodeRunActor state mapping ────────────────────────────
//
// The richer-than-backend invariant lives here. The nodeRunActor has one
// `cancelled` outcome per reason; the backend stores `cancelled` and the
// status row's `cancel_reason` says which. Every cancelled row answers
// an event, and only the reason `user` answers USER_STOP.

export type RunStatusEvent =
  | { type: 'RUN_OK'; tally: RunTally; error_message?: string }
  | { type: 'RUN_FAILED'; error_message: string; error_traceback?: string }
  | { type: 'UPSTREAM_FAILED'; upstreamNodeId?: string; upstreamRunId?: string }
  | { type: 'USER_STOP' }
  | { type: 'NOT_RUN' }
  | { type: 'INTERRUPTED' }
  | { type: 'ENGINE_FAILED' }
  | { type: 'CANCELLED'; cancelReason?: string }
  | { type: 'ORPHAN_DETECTED'; pipelineStderrTail?: string }
  | { type: 'CACHE_HIT'; cacheKey: string; originalRunId?: string }
  | { type: 'STALE'; dependencyChange?: string }
  | { type: 'HEARTBEAT'; runId: string; tally?: RunTally }
  | { type: 'TALLY'; tally: RunTally }
  | { type: 'NO_RECORD' }
  | { type: 'CLEARED'; clearedReason?: string }
  | null;

/**
 * Translate one backend per-node state row into the matching
 * nodeRunActor event. `null` means "no transition needed" (e.g. the
 * status is `pending` and the actor is already in `queued`).
 */
export function runStatusToNodeState(
  state: BackendNodeState,
): RunStatusEvent {
  // Cache-hit wins over `state.status`. The backend reports a successful
  // cache reuse with `status: 'completed'`, but we want the node state machine to land
  // in `cached` rather than `succeeded` so the streaming actor never
  // spawns (no logs to stream) and the MethodPanel can render the
  // cache-hit banner.
  if (state.cache_hit) {
    return {
      type: 'CACHE_HIT',
      cacheKey: state.cache_key ?? '',
      originalRunId: state.original_run_id ?? undefined,
    };
  }
  const tally = state.tally ?? undefined;
  switch (state.status) {
    case 'pending':
      // No event — the parent moves every spawned child to `queued`
      // by sending `RUN` on `submitting.onDone` (with the resolved
      // jobId). Polling-emitted HEARTBEAT/RUN_OK/RUN_FAILED then drive
      // the rest of the lifecycle. By the time the polling service
      // sees a `pending` row, the child is already in `queued`.
      return null;
    case 'running':
      // The polling service uses HEARTBEAT (with runId) to flip the
      // node into `running`. Fan-out tally updates use TALLY.
      if (tally) return { type: 'TALLY', tally };
      return null;
    case 'completed':
    case 'mixed': {
      const t = tally ?? { running: 0, completed: 1, failed: 0 };
      // `mixed` aggregate carries the failed-sample `error` string
      // (the status route's aggregation in run_state.py). Forward it so nodeRunActor.completed_with_failures
      // has something to render in the Inspector's node-error-box.
      // `completed` (no failures) never has `state.error`, so the field
      // stays undefined for the happy path.
      if (state.status === 'mixed' && state.error) {
        return { type: 'RUN_OK', tally: t, error_message: state.error };
      }
      return { type: 'RUN_OK', tally: t };
    }
    case 'failed':
      return {
        type: 'RUN_FAILED',
        error_message: state.error ?? 'failed',
      };
    case 'cancelled':
      // The row's reason says why, and each reason has its own outcome.
      // Only `user` is the user's stop; a reason not listed here, or a
      // row with none, is cancelled with the server's text kept.
      switch (state.cancel_reason) {
        case 'user':
          return { type: 'USER_STOP' };
        case 'upstream_failed':
          // An id the row lacks stays absent: nothing stands in for it.
          return {
            type: 'UPSTREAM_FAILED',
            upstreamNodeId: state.upstream_node_id ?? undefined,
            upstreamRunId:
              state.upstream_run_id ?? state.cancelled_due_to_run_id ?? undefined,
          };
        case 'not_run':
          return { type: 'NOT_RUN' };
        case 'interrupted':
          return { type: 'INTERRUPTED' };
        case 'engine_failed':
          return { type: 'ENGINE_FAILED' };
        default:
          return state.cancel_reason
            ? { type: 'CANCELLED', cancelReason: state.cancel_reason }
            : { type: 'CANCELLED' };
      }
    case 'no_record':
      // The pipeline ended and its record holds nothing for the node:
      // it shows no mark.
      return { type: 'NO_RECORD' };
    case 'cleared':
      // A draft-mode step whose draft's results were cleared after the
      // pipeline ran; the reason is the one the record gives.
      return state.cleared_reason
        ? { type: 'CLEARED', clearedReason: state.cleared_reason }
        : { type: 'CLEARED' };
    default:
      return null;
  }
}

/**
 * Each node's recorded end state, for restoring an ended pipeline.
 *
 * The outcome is `runStatusToNodeState`'s event for the node. The run a
 * node keeps follows the poller's rule: a node the poller would send a
 * heartbeat (not a cache hit; running, completed, failed or mixed; at
 * least one run id) keeps the newest started run, else its first run id,
 * with the heartbeat's tally; a cancelled node keeps its newest started
 * run only; a cache hit keeps no run of its own. A node with no outcome
 * (no record, still pending, or running) is left out and stays `idle`.
 *
 * Args:
 *     nodeStates: The status route's node states, keyed by node id.
 *
 * Returns:
 *     One restore per node that has a recorded end state, keyed by node id.
 */
export function restoreNodeStates(
  nodeStates: Record<string, BackendNodeState>,
): Record<string, NodeRestore> {
  const out: Record<string, NodeRestore> = {};
  for (const [nodeId, s] of Object.entries(nodeStates)) {
    const evt = runStatusToNodeState(s);
    if (!evt) continue;
    let outcome: RestoredOutcome;
    switch (evt.type) {
      case 'NO_RECORD':
      case 'TALLY':
      case 'HEARTBEAT':
      case 'ORPHAN_DETECTED':
      case 'STALE':
        continue;
      default:
        outcome = evt;
    }
    const runIds = s.run_ids ?? [];
    const heartbeat =
      !s.cache_hit &&
      (s.status === 'running' ||
        s.status === 'completed' ||
        s.status === 'failed' ||
        s.status === 'mixed') &&
      runIds.length > 0;
    const restore: NodeRestore = { outcome };
    if (heartbeat) {
      restore.runId = s.newest_started_run_id ?? runIds[0];
      if (s.tally) restore.tally = s.tally;
    } else if (s.status === 'cancelled' && s.newest_started_run_id) {
      restore.runId = s.newest_started_run_id;
    }
    out[nodeId] = restore;
  }
  return out;
}

// ── nodeRunActor state → coarse RunStatus mapping ─────────────────────
//
// The reverse direction of `runStatusToNodeState`. The actor knows the
// rich state value (e.g. `cancelled.becauseUpstream`); SvelteFlow's
// CustomNode only needs the coarse class for CSS selection (border
// color, icon, etc). This collapses the richer chart back to the same
// strings the backend emits — `data.runStatus` therefore stays the
// denormalized view of the actor, written FROM the actor.
//
// `value` shape from xstate v5: a string for top-level states (e.g.
// `'running'`) or an object `{ parent: 'child' }` for nested states
// (e.g. `{ cancelled: 'becauseUpstream' }`).

export type NodeRunValue = string | Record<string, string | object>;

/**
 * Map a nodeRunActor snapshot value to the coarse RunStatus
 * string. Returns ``'idle'`` when the value is unrecognised (defensive
 * default; preserves the canvas's "blank slate" colour).
 */
export function stateValueToRunStatus(value: NodeRunValue): RunStatus {
  // Top-level: string state.
  if (typeof value === 'string') {
    switch (value) {
      case 'idle':
        return 'idle';
      case 'queued':
        return 'pending';
      case 'running':
        return 'running';
      case 'succeeded':
        return 'completed';
      case 'cached':
        // A reused run is drawn apart from one that ran.
        return 'cached';
      case 'completed_with_failures':
        return 'mixed';
      case 'failed':
      case 'orphaned':
        return 'failed';
      case 'stale':
        // No coarse equivalent — render as idle so it doesn't masquerade
        // as a successful run.
        return 'idle';
      case 'cleared':
        return 'cleared';
      default:
        return 'idle';
    }
  }
  // Nested: object {parent: child}. Only `cancelled` has substates in
  // the current chart; every one collapses to `cancelled` for the
  // CSS layer.
  const key = Object.keys(value)[0];
  if (key === 'cancelled') return 'cancelled';
  // Unknown nested shape — fall through to idle.
  return 'idle';
}

// ── pollNodeStatus ─────────────────────────────────────────────────────
//
// Fetches the job status every second and translates node_states into
// typed events sent into the parent (`pipelineRunActor`), which fans
// them out to children. POSTs `/api/wfc/refresh` on terminal status and
// stops the timer on terminal status or a 404 (the server knows no such
// pipeline). A failed request (no connection, a restarting server) keeps
// the nodes as they are and is retried: once the server answers again,
// from the pipeline's record after a restart, polling carries on. Only
// failures lasting POLL_RETRY_BOUND_MS end it.

/** How long failed status requests are retried before polling ends (ms):
 * about two of the server's stall windows (60 s each), long enough for a
 * restarted server to find the pipeline's record and answer for it. */
export const POLL_RETRY_BOUND_MS = 120_000;

// Terminal overall_status values that should fire PIPELINE_DONE and
// stop the polling actor. `cancelled` belongs here: after the cancel
// endpoint flips a job's running rows to `cancelled`, the backend's
// status response correctly reports `overall_status: "cancelled"` and
// the polling loop must terminate — without this, the actor would
// keep polling until the page is refreshed.
const TERMINAL_OVERALL_STATUSES = new Set<string | undefined>([
  'completed',
  'failed',
  'completed_with_failures',
  'cancelled',
]);

export function isTerminalOverallStatus(s: string | undefined): boolean {
  return TERMINAL_OVERALL_STATUSES.has(s);
}

export interface PollInput {
  jobId: string | null;
  nodeIds: string[];
}

export const pollNodeStatus = fromCallback<{ type: string }, PollInput>(
  ({ input, sendBack }) => {
    const { jobId } = input;
    if (!jobId) return () => {};

    let stopped = false;
    // Track which nodes have already received their first HEARTBEAT so
    // we don't keep flipping them through `running` on every tick.
    const heartbeatSent = new Set<string>();

    // When the status requests started failing (a lost connection, a
    // restarting server), or null while they succeed.
    let failingSince: number | null = null;

    const end = () => {
      stopped = true;
      sendBack({ type: 'PIPELINE_DONE' } as never);
    };

    const tick = async () => {
      if (stopped) return;
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      let result: any;
      try {
        const resp = await fetch(`/api/workflow/status/${jobId}`);
        if (resp.status === 404) {
          // The server knows no such pipeline: nothing more will come.
          end();
          return;
        }
        if (!resp.ok) throw new Error(`status ${resp.status}`);
        result = await resp.json();
      } catch {
        // A lost connection is never a terminal status: the nodes stay
        // as they are and the next tick asks again, until the failures
        // have lasted POLL_RETRY_BOUND_MS.
        const now = Date.now();
        if (failingSince === null) failingSince = now;
        if (now - failingSince >= POLL_RETRY_BOUND_MS) end();
        return;
      }
      failingSince = null;
      if (stopped) return;
      try {
        if (result.node_states) {
          for (const [nodeId, raw] of Object.entries(result.node_states)) {
            const s = raw as BackendNodeState;
            const runIds = s.run_ids ?? [];
            // The polling service ONLY emits typed events into the
            // parent actor — it never writes `data.runStatus` directly.
            // The bridge that mirrors the actor's snapshot back into
            // `data.runStatus` (for SvelteFlow's coarse CSS class
            // selection) lives in `root.ts::bridgeChildSnapshots`.
            // Single-source invariant: the actor is authoritative;
            // `data.runStatus` is a denormalized view of it, written
            // FROM the actor, never bypassing it.
            // First time we see a non-pending status, send HEARTBEAT so
            // the child flips from queued to running. Subsequent ticks just
            // update tally. The heartbeat names the run whose log the
            // Output tab streams: the answer's newest started run, which
            // is never a row that reused another run (it ran nothing and
            // has no log), else the first of the run ids.
            // Cache-hit short-circuit.
            // A row with the cache-hit mark sends no HEARTBEAT, so the
            // child never enters `running` and the streaming actor is
            // never spawned for it. The node is not counted as having had
            // its heartbeat: the mark can arrive before the node's other
            // samples have rows, and a later answer without the mark
            // sends the heartbeat then.
            const firstNonPending =
              !s.cache_hit &&
              !heartbeatSent.has(nodeId) &&
              (s.status === 'running' ||
                s.status === 'completed' ||
                s.status === 'failed' ||
                s.status === 'mixed') &&
              runIds.length > 0;
            if (firstNonPending) {
              heartbeatSent.add(nodeId);
              sendBack({
                type: 'NODE_HEARTBEAT',
                nodeId,
                runId: s.newest_started_run_id ?? runIds[0],
                tally: s.tally,
              } as never);
            }
            // If this same tick observed the node as already terminal,
            // remember to defer the terminal event by an animation frame
            // so Svelte paints `running` before the child transitions to
            // succeeded/failed. Without this, both child transitions
            // batch into one paint and the user sees pending → completed
            // with no visible `running` flash.
            const deferTerminal = firstNonPending && s.status !== 'running';

            const evt = runStatusToNodeState(s);
            if (!evt) continue;
            // A cancelled node keeps its newest run that started, when the
            // answer names one, so the Inspector can show that run's output.
            const startedRunId =
              s.status === 'cancelled' ? (s.newest_started_run_id ?? undefined) : undefined;
            // Wrap node-event in a NODE_* event the parent dispatches.
            const eventForParent =
              evt.type === 'RUN_OK'
                ? {
                    type: 'NODE_RUN_OK',
                    nodeId,
                    tally: evt.tally,
                    error_message: evt.error_message,
                  }
                : evt.type === 'RUN_FAILED'
                  ? {
                      type: 'NODE_RUN_FAILED',
                      nodeId,
                      runId: runIds[0] ?? '?',
                      error_message: evt.error_message,
                      error_traceback: evt.error_traceback,
                    }
                  : evt.type === 'UPSTREAM_FAILED'
                    ? {
                        type: 'NODE_UPSTREAM_FAILED',
                        nodeId,
                        upstreamNodeId: evt.upstreamNodeId,
                        upstreamRunId: evt.upstreamRunId,
                      }
                    : evt.type === 'USER_STOP'
                      ? { type: 'NODE_USER_STOP', nodeId }
                      : evt.type === 'NOT_RUN'
                        ? { type: 'NODE_NOT_RUN', nodeId }
                      : evt.type === 'INTERRUPTED'
                        ? { type: 'NODE_INTERRUPTED', nodeId }
                      : evt.type === 'ENGINE_FAILED'
                        ? { type: 'NODE_ENGINE_FAILED', nodeId }
                      : evt.type === 'CANCELLED'
                        ? { type: 'NODE_CANCELLED', nodeId, cancelReason: evt.cancelReason }
                      // The pipeline ended with no record of the node: it
                      // leaves `queued`. CLEARED is not forwarded here.
                      : evt.type === 'NO_RECORD'
                        ? { type: 'NODE_NO_RECORD', nodeId }
                      : evt.type === 'TALLY'
                        ? { type: 'NODE_TALLY', nodeId, tally: evt.tally }
                        : evt.type === 'HEARTBEAT'
                          ? {
                              type: 'NODE_HEARTBEAT',
                              nodeId,
                              runId: evt.runId,
                              tally: evt.tally,
                            }
                          : evt.type === 'CACHE_HIT'
                            ? {
                                type: 'NODE_CACHE_HIT',
                                nodeId,
                                cacheKey: evt.cacheKey,
                                originalRunId: evt.originalRunId,
                              }
                            : null;
            if (eventForParent) {
              if (deferTerminal) {
                // 150ms is long enough for the user to perceive the
                // `running` state before terminal arrives — anything
                // shorter and Svelte's batched paint can collapse the
                // two transitions into one frame.
                const evtToSend = eventForParent;
                setTimeout(() => {
                  if (!stopped) sendBack(evtToSend as never);
                }, 150);
              } else if (startedRunId !== undefined) {
                sendBack({ ...eventForParent, runId: startedRunId } as never);
              } else {
                sendBack(eventForParent as never);
              }
            }
          }
        }

        if (result.error) {
          const raw = result.error;
          const err: PipelineError =
            typeof raw === 'string'
              ? { message: raw, kind: 'unknown' }
              : { message: raw.message ?? String(raw), kind: raw.kind, hint: raw.hint };
          sendBack({ type: 'PIPELINE_ERROR', error: err } as never);
        }

        const overall = result.overall_status;
        // A clean `completed` run is done immediately. A failure/partial
        // run (`failed` / `cancelled` / `completed_with_failures`) is only
        // "done" once the backend run thread has exited (`thread_alive ===
        // false`) — that is exactly when the pipeline-end cancelled-row
        // walk has committed. Stopping earlier (the moment `overall` first
        // reads `failed`) freezes downstream nodes in `queued` → `pending`,
        // because their `cancelled` rows aren't written yet. Waiting lets
        // the next tick observe them and flip the nodes to `cancelled`.
        if (
          isTerminalOverallStatus(overall) &&
          (overall === 'completed' || result.thread_alive === false)
        ) {
          // Fire-and-forget /api/wfc/refresh so we don't await — awaiting
          // would let `stopped` get set before the deferred per-node
          // setTimeouts fire.
          fetch('/api/wfc/refresh', { method: 'POST' }).catch(() => {});
          // Defer PIPELINE_DONE so it lands AFTER any per-node terminal
          // events deferred earlier in this tick (each at 150ms). 250ms
          // here gives those a 100ms safety margin before pipelineRun
          // transitions to `done` (which stops the polling actor and
          // sets `stopped = true`, short-circuiting any not-yet-fired
          // per-node deferrals).
          setTimeout(() => {
            stopped = true;
            sendBack({ type: 'PIPELINE_DONE' } as never);
          }, 250);
        }
      } catch {
        end();
      }
    };

    // Drive the first tick immediately so the user sees movement; then
    // every 1s. Snakemake's startup latency already eats several ticks
    // before any node has a runId; a 1s cadence gets the user out of
    // that visual dead zone quickly without meaningfully increasing
    // backend load for a dev-grade tool.
    void tick();
    const timer = setInterval(tick, 1000);

    return () => {
      stopped = true;
      clearInterval(timer);
    };
  },
);

// ── subscribeSSE ───────────────────────────────────────────────────────

export interface SSEInput {
  runId: string;
  fullMode?: boolean;
}

// Grace window for EventSource errors. The browser's built-in
// auto-reconnect (~3s default) keeps retrying on its own, sending the
// last event id so the server resumes where the stream stopped; we only
// escalate to the machine if the failure persists past this window
// without a successful reconnect or message. The window is the status poller's retry
// bound, so a running node's log stream survives a server restart as
// long as the poller does.
const SSE_ERROR_GRACE_MS = POLL_RETRY_BOUND_MS;

export const subscribeSSE = fromCallback<{ type: string }, SSEInput>(
  ({ input, sendBack }) => {
    const { runId, fullMode } = input;
    if (!runId) return () => {};

    const qs = fullMode ? '?full=1' : '';
    const url = `/api/wfc/run/${encodeURIComponent(runId)}/stream-logs${qs}`;
    const es = new EventSource(url);
    let errorTimer: ReturnType<typeof setTimeout> | null = null;
    let closed = false;

    const clearGrace = () => {
      if (errorTimer !== null) {
        clearTimeout(errorTimer);
        errorTimer = null;
      }
    };

    // A reconnect the server answered clears the grace window, so a quiet
    // running step's resumed stream is not later declared lost.
    es.onopen = () => {
      clearGrace();
    };
    es.onmessage = ev => {
      // Any message clears the grace window — connection is alive.
      clearGrace();
      try {
        const p = JSON.parse(ev.data);
        if (p.type === 'stdout' || p.type === 'stderr') {
          sendBack({
            type: 'SSE_LINE',
            kind: p.type,
            line: p.data ?? '',
          } as never);
        } else if (p.type === 'terminal') {
          sendBack({
            type: 'SSE_TERMINAL',
            status: p.status ?? null,
            error_message: p.error_message ?? null,
            error_traceback: p.error_traceback ?? null,
          } as never);
          closed = true;
          es.close();
        }
      } catch {
        /* malformed frame — ignore */
      }
    };
    es.onerror = () => {
      // Don't close the EventSource — let the browser's built-in
      // auto-reconnect try to recover. We escalate to the machine only
      // if the failure persists past the grace window.
      if (closed || errorTimer !== null) return;
      errorTimer = setTimeout(() => {
        errorTimer = null;
        if (closed) return;
        closed = true;
        sendBack({ type: 'SSE_ERROR' } as never);
        es.close();
      }, SSE_ERROR_GRACE_MS);
    };

    return () => {
      closed = true;
      clearGrace();
      es.close();
    };
  },
);
