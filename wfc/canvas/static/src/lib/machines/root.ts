/**
 * Module-level root actor for the canvas lifecycle.
 *
 * Exports a singleton `pipelineRunActor` started once at app mount.
 * Components import this directly rather than going through Svelte
 * context. In DEV the Stately Inspector is
 * wired so a maintainer can observe the actor tree live; the
 * `@statelyai/inspect` import is gated behind `import.meta.env.DEV`
 * so Vite tree-shakes it out of the production bundle.
 */
import {
  createActor,
  fromPromise,
  type InspectionEvent,
  type Observer,
  type Subscribable,
} from 'xstate';
import { writable, get } from 'svelte/store';
import {
  runState,
  setPipelineError,
  updateNodeData,
} from '../builder/stores';
import {
  makePipelineRunMachine,
  type PipelinePayload,
} from './pipelineRun.machine';
import { makeNodeRunMachine, type NodeRunActor } from './nodeRun.machine';
import { makeStreamingMachine } from './streaming.machine';
import {
  submitPipeline,
  pollNodeStatus,
  subscribeSSE,
  cancelJob,
  stateValueToRunStatus,
  restoreNodeStates,
  type BackendNodeState,
  type NodeRunValue,
} from './services';
import {
  makeParamEditorAggregatorMachine,
  childSettledBetween,
  isChildEditing,
  type ChildActor,
  type ParamEditorAggregatorActor,
} from './paramEditorAggregator.machine';

/**
 * DEV-only Stately Inspector callback.
 *
 * Captured at module load (top-level await) and passed both to the
 * pipelineRunActor below AND exported for paramEditorActor instances
 * spawned by ValueList rows. The param-editor actors are NOT nested
 * under pipelineRunActor — they
 * form their own inspector tree root, so each ValueList row attaches
 * the same callback to its own `createActor()` call to surface
 * transitions in the same DEV inspector tab.
 *
 * Production builds: `import.meta.env.DEV` is statically `false` and
 * Vite tree-shakes the dynamic import below, so this stays `undefined`
 * and `createActor({ inspect })` is a no-op.
 */
export let inspect: Observer<InspectionEvent> | undefined;

// Inspector handle kept module-local so `startInspector()` (called from
// the DevToolbar "Open Inspector" button) can defer `window.open()` to
// a real user-gesture context. Browsers block popups opened during
// module init; gating the open behind a click makes the popup land
// reliably every time. Until the button is clicked the inspect
// callback still buffers events into the adapter's deferred queue
// (capped at maxDeferredEvents below), and they flush on connect.
let _inspector: { start: () => void; inspect: Observer<InspectionEvent> } | undefined;

if (import.meta.env.DEV) {
  // Top-level `await` — Vite tree-shakes the entire branch out of prod
  // when `import.meta.env.DEV` is statically `false`, so the dynamic
  // import is excluded from the production bundle. The await ensures
  // `inspect` is assigned BEFORE `createActor()` runs below — without
  // it, xstate captures `undefined` and the inspector tab never
  // connects.
  try {
    const mod = await import('@statelyai/inspect');
    _inspector = mod.createBrowserInspector({
      autoStart: false,
      // Default is 200 — bump generously since we hold events between
      // page-load and the user clicking "Open Inspector". Dev-only.
      maxDeferredEvents: 5000,
    });
    inspect = _inspector.inspect;
    // eslint-disable-next-line no-console
    console.info(
      '[xstate] Stately Inspector wired (deferred). ' +
        'Click DEV → "Open Inspector" to attach the popup at ' +
        'https://stately.ai/registry/inspect.',
    );
  } catch {
    /* inspector unavailable — silently skip */
  }
}

/**
 * Open (or reopen) the Stately Inspector popup. Must be called from a
 * user gesture handler — e.g., the DevToolbar button — so the browser's
 * popup blocker treats `window.open()` as user-initiated. Returns
 * `false` when the inspector wasn't wired (prod build, or the dynamic
 * import failed); the caller can surface a flash in that case.
 */
export function startInspector(): boolean {
  if (!_inspector) return false;
  _inspector.start();
  return true;
}

// Wire the streaming machine (not the raw callback) as the
// `streamingActor` slot on nodeRunActor. The streaming machine internally
// invokes `subscribeSSE` to wrap the EventSource. Routing through the
// machine gives the InspectorPanel a typed snapshot value
// (connecting/streaming/succeeded/failed/cancelled) to read via
// `nodeRunActor.snapshot.children.streaming`.
const wiredStreamingMachine = makeStreamingMachine().provide({
  actors: { subscribeSSE },
});

const wiredNodeRunMachine = makeNodeRunMachine().provide({
  actors: { streamingActor: wiredStreamingMachine },
});

// ── Param-editor aggregator singleton ─────────────────────────────────
//
// Every ValueList row REGISTERs its paramEditorActor / variantActor on
// mount and UNREGISTERs on destroy. The pipelineRunActor's `preflight`
// invokes a tiny `awaitAllCommitted` actor that subscribes here and
// resolves on `idle/allCommitted → committingAll → allCommitted`.
//
// Lives in its own inspector tree root (paramEditor children are not
// nested under pipelineRunActor).
export const paramEditorAggregator: ParamEditorAggregatorActor = createActor(
  makeParamEditorAggregatorMachine(),
  { inspect },
) as ParamEditorAggregatorActor;
paramEditorAggregator.start();

// Bridge: every registered child's snapshot transitions are forwarded
// as CHILD_SETTLED events by the aggregator's one settle rule
// (`childSettledBetween`: a commit attempt that ended, refused or not, or
// an editing state left some other way). We track subscriptions per-child
// (by actor reference) so a re-REGISTER (HMR / inspector tab swap)
// doesn't double-subscribe.
const childAggregatorSubs = new WeakMap<ChildActor, () => void>();
const childAggregatorIds = new WeakMap<ChildActor, string>();

/**
 * True while any registered parameter editor is open or holds an
 * uncommitted draft. Reactive: the Runs Preview shows run counts only
 * while this is true, and a lock is cleared the moment it turns true.
 */
export const editorsDirty = writable(false);

function refreshEditorsDirty(): void {
  const dirty = hasDirtyEditors();
  if (get(editorsDirty) !== dirty) editorsDirty.set(dirty);
}

function bridgeChildToAggregator(id: string, child: ChildActor): void {
  if (childAggregatorSubs.has(child)) return;
  childAggregatorIds.set(child, id);
  let last: unknown = child.getSnapshot().value;
  // Both row machines' snapshots carry `value`; subscribing through the
  // common supertype avoids calling a union of incompatible overloads.
  const source: Subscribable<{ value: unknown }> = child;
  const sub = source.subscribe(snap => {
    const now: unknown = snap.value;
    if (childSettledBetween(last, now)) {
      paramEditorAggregator.send({ type: 'CHILD_SETTLED', id });
    }
    last = now;
    refreshEditorsDirty();
  });
  childAggregatorSubs.set(child, () => sub.unsubscribe());
}

function unbridgeChild(child: ChildActor): void {
  const cleanup = childAggregatorSubs.get(child);
  if (cleanup) {
    cleanup();
    childAggregatorSubs.delete(child);
    childAggregatorIds.delete(child);
  }
}

/**
 * Public hooks ValueList.svelte calls on mount/destroy. Wraps the
 * REGISTER/UNREGISTER events plus the snapshot bridge so the component
 * doesn't need to know aggregator internals.
 */
export function registerEditorChild(id: string, child: ChildActor): void {
  paramEditorAggregator.send({ type: 'REGISTER', id, actor: child });
  bridgeChildToAggregator(id, child);
  refreshEditorsDirty();
}

export function unregisterEditorChild(id: string, child: ChildActor): void {
  paramEditorAggregator.send({ type: 'UNREGISTER', id });
  unbridgeChild(child);
  refreshEditorsDirty();
}

/**
 * Returns true iff the aggregator currently has any registered child
 * in an editing-shaped state. Used by Toolbar / InspectorPanel for
 * Lock All button visibility.
 */
export function hasDirtyEditors(): boolean {
  for (const child of Object.values(
    paramEditorAggregator.getSnapshot().context.children,
  )) {
    if (isChildEditing(child)) return true;
  }
  return false;
}

/**
 * Same as hasDirtyEditors but scoped to a single nodeId. The aggregator
 * keys children by `${nodeId}::${paramName}::...` so a prefix match is
 * sufficient. Used by InspectorPanel for the per-node Lock All button.
 */
export function nodeHasDirtyEditors(nodeId: string): boolean {
  const prefix = `${nodeId}::`;
  for (const [id, child] of Object.entries(
    paramEditorAggregator.getSnapshot().context.children,
  )) {
    if (!id.startsWith(prefix)) continue;
    if (isChildEditing(child)) return true;
  }
  return false;
}

/**
 * Returns a list of "node · param" tuples for currently-dirty children.
 * Used by Toolbar's confirm-and-lock dialog to tell the user which rows
 * they're committing. Each tuple is "{nodeId}::{paramName}" — the
 * caller is responsible for looking up the node label.
 */
export function dirtyEditorIds(): string[] {
  const out: string[] = [];
  for (const [id, child] of Object.entries(
    paramEditorAggregator.getSnapshot().context.children,
  )) {
    if (isChildEditing(child)) out.push(id);
  }
  return out;
}

/**
 * Imperative await: send COMMIT_ALL to the aggregator and resolve when
 * it reaches `allCommitted`. The pipelineRunActor's `preflight` invokes
 * this via fromPromise; Toolbar's Run-button confirm-and-lock can also
 * call it directly when it needs to stop and check for invalid rows
 * before submitting.
 */
export function awaitAllCommitted(): Promise<void> {
  return new Promise(resolve => {
    paramEditorAggregator.send({ type: 'COMMIT_ALL' });
    if (paramEditorAggregator.getSnapshot().value === 'allCommitted') {
      resolve();
      return;
    }
    const sub = paramEditorAggregator.subscribe(snap => {
      if (snap.value === 'allCommitted') {
        sub.unsubscribe();
        resolve();
      }
    });
  });
}

const machine = makePipelineRunMachine().provide({
  actors: {
    submitPipeline,
    pollNodeStatus,
    streamingActor: wiredStreamingMachine,
    nodeRunActor: wiredNodeRunMachine,
    awaitAllCommitted: fromPromise(async () => {
      await awaitAllCommitted();
    }),
  },
});

export const pipelineRunActor = createActor(machine, {
  input: { pipeline: { nodes: [] } },
  inspect,
});
pipelineRunActor.start();

// Bridge actor state into the `runState` writable, which the toolbar
// status bar and banner read.
//
// Also bridges `context.jobId` (= the pipeline_id returned by
// /api/workflow/run) into the canvas-level
// `canvasPipelineId` store so a later load sees the canvas's
// pipeline as soon as submit resolves. The store stays in sync:
//   - submitting.onDone assigns context.jobId → bridge writes store
//   - RESET clears context.jobId → bridge writes null
let _lastBridgedJobId: string | null = null;
// The mirror's writes, chained so they land in the order the ids changed.
let _jobIdMirror: Promise<void> = Promise.resolve();

/**
 * Settles once every `jobId` change so far has been mirrored into
 * `canvasPipelineId`.
 *
 * The mirror writes through a lazy import, so a write can land after the
 * event that caused it has returned. A caller that sets `canvasPipelineId`
 * itself after sending the machine an event (Open in Canvas) waits for this
 * first, or the late write would overwrite its own.
 *
 * Returns:
 *     A promise that settles when the mirror has caught up.
 */
export function jobIdMirrorSettled(): Promise<void> {
  return _jobIdMirror;
}

pipelineRunActor.subscribe(snap => {
  const v = snap.value;
  const stateName = typeof v === 'string' ? v : Object.keys(v)[0] ?? 'idle';
  const running =
    stateName === 'preflight' ||
    stateName === 'submitting' ||
    stateName === 'polling';
  runState.update(rs => ({
    ...rs,
    running,
    jobId: snap.context.jobId,
  }));
  if (snap.context.pipelineError) {
    setPipelineError(snap.context.pipelineError);
  }
  // Mirror jobId into canvasPipelineId. Lazy import keeps the module
  // import graph (root.ts ↔ stores.ts ↔ pipeline.ts) acyclic.
  const newPid = snap.context.jobId;
  if (newPid !== _lastBridgedJobId) {
    _lastBridgedJobId = newPid;
    _jobIdMirror = _jobIdMirror
      .then(() => import('../builder/pipeline.js'))
      .then(m => {
        m.canvasPipelineId.set(newPid);
      })
      .catch(() => {});
  }
});

// ── Per-node bridge: actor snapshot → data.runStatus / runTally / clearedReason ──
//
// Single-source invariant: the nodeRunActor is authoritative; CustomNode's CSS-class lookup of
// `data.runStatus` is a denormalized view of that actor, written FROM
// the actor — never bypassing it.
//
// This block subscribes to every spawned `nodeRunActor` once and
// forwards each snapshot tick into `updateNodeData`. We track which
// refs we've already subscribed to (by reference identity) so a parent
// re-render doesn't double-subscribe; on RESET the parent stops the old
// refs and the unsubscribe runs.

const childSubs = new WeakMap<NodeRunActor, () => void>();

function bridgeChildSnapshots(
  refs: Record<string, NodeRunActor>,
): void {
  // Subscribe new children, and write each one's current state at once:
  // a subscriber hears only later changes, so a node already queued
  // (Watch) would show no mark until its first answer, and a node already
  // in its end state (a restore) never notifies at all.
  for (const [nodeId, ref] of Object.entries(refs)) {
    if (childSubs.has(ref)) continue;
    const write = (childSnap: ReturnType<NodeRunActor['getSnapshot']>) => {
      try {
        updateNodeData(nodeId, {
          runStatus: stateValueToRunStatus(childSnap.value as NodeRunValue),
          runTally: childSnap.context.tally ?? childSnap.context.finalTally,
          clearedReason: childSnap.context.clearedReason,
        });
      } catch {
        /* node may have been deleted from the canvas mid-run */
      }
    };
    const sub = ref.subscribe(write);
    childSubs.set(ref, () => sub.unsubscribe());
    write(ref.getSnapshot());
  }
}

pipelineRunActor.subscribe(snap => {
  bridgeChildSnapshots(snap.context.nodeRefs);
});

/**
 * Send the RUN_CLICKED event to the singleton with a snapshot of the
 * current pipeline. The Toolbar calls this.
 */
export function dispatchRun(pipeline: PipelinePayload): void {
  pipelineRunActor.send({ type: 'RUN_CLICKED', pipeline });
}

/**
 * Attach the canvas to a pipeline that is already running (History's
 * "Watch in canvas"): the pipeline machine goes straight to polling under
 * `pipelineId`, with one node actor per method node of `pipeline` (the
 * document just loaded onto the canvas). From a run already being watched
 * this switches: that run's node actors and poller stop; it is not
 * cancelled. The caller asks the user first.
 */
export function dispatchAttach(pipelineId: string, pipeline: PipelinePayload): void {
  pipelineRunActor.send({ type: 'ATTACH', jobId: pipelineId, pipeline });
}

/**
 * Show an ended pipeline as it ended: the pipeline machine lands in `done`
 * under `pipelineId`, with one node actor per method node of `pipeline`
 * (the document just loaded onto the canvas), each put straight into the
 * end state the status route's `nodeStates` record for it. No poller, no
 * `running` phase, no log stream. A node with no recorded end state stays
 * without a mark.
 *
 * Args:
 *     pipelineId: The ended pipeline's id.
 *     pipeline: The document loaded onto the canvas for it.
 *     nodeStates: The status route's node states, keyed by node id.
 */
export function dispatchRestore(
  pipelineId: string,
  pipeline: PipelinePayload,
  nodeStates: Record<string, BackendNodeState>,
): void {
  pipelineRunActor.send({
    type: 'RESTORE',
    jobId: pipelineId,
    pipeline,
    nodes: restoreNodeStates(nodeStates),
  });
}

/**
 * Reset the actor tree (tear down all spawned children, clear context).
 * Called by `clearRunState()` so the canvas Clear button still wipes
 * lifecycle state along with nodes/edges.
 */
export function dispatchReset(): void {
  pipelineRunActor.send({ type: 'RESET' });
}

/**
 * Stop the in-flight run. Cascades USER_STOP to every still-running
 * child nodeRunActor and moves the pipeline actor to `done`.
 *
 * Also fires a backend cancel POST so the
 * Snakemake subprocess (and its descendants) is terminated and the
 * affected run rows flip to ``cancelled`` with
 * ``error_message="Cancelled by user"``.  Fire-and-forget — the local
 * USER_STOP transition does not depend on the network call succeeding.
 */
export function dispatchUserStop(): void {
  const jobId = pipelineRunActor.getSnapshot().context.jobId;
  if (jobId) {
    cancelJob(jobId).catch(err => {
      // eslint-disable-next-line no-console
      console.warn('[dispatchUserStop] cancel POST failed:', err);
    });
  }
  pipelineRunActor.send({ type: 'USER_STOP' });
}
