/**
 * Shared pipeline export and import logic.
 *
 * The run/polling lifecycle lives in `machines/`. This module holds the
 * export / load helpers, the one entry every load goes through
 * (`loadIntoCanvas`), Tidy, the Load-in-Canvas gates and thin re-exports of
 * the pure compile functions.
 */
import { get, writable, type Writable } from 'svelte/store';
import { nodes, edges, pipelineName, clearRunState, resetNodeCounter, modules, pipelineVariables, newCanvasGeneration, showFlash, runState } from './stores.js';
import { dispatchRun, paramEditorAggregator } from '../machines/root.js';
import { methodNode, inputSelectorNode, runReferenceNode } from './nodeData.js';
import { layoutByDepth, placeUnplaced } from './layout.js';
import { pushState, setBindingsAccess } from './undo.js';
import {
  linkEndName, linkTargetInput, leftOutNotice, type LeftOutLink as LeftOutLinkWords,
} from '../graph/linkInput.js';
import type { PipelineJSON, PipelineLink, CanvasNodeData, MethodDef } from '../shared/types.js';
import type { Node, Edge } from '@xyflow/svelte';
import type { BoundVariablesMap } from './compile.js';

// The canvas's pipeline id lives with the Builder's stores, so an undo
// snapshot can hold it; the load helpers here set it.
export { canvasPipelineId } from './stores.js';
import { canvasPipelineId } from './stores.js';

/**
 * Per-row binding markers from the most recent `loadPipeline()` call.
 * ValueList reads this on spawn so each row's `paramEditorActor` lands
 * in `bound` when its key is present. Cleared on every `loadPipeline`
 * invocation (set to the new pipeline's markers, or {} if none).
 *
 * Key shape matches `BoundVariablesMap`:
 *   - base:    `${nodeId}::${paramName}`
 *   - variant: `${nodeId}::${paramName}::${variantName}`
 */
export const pendingBoundVariables: Writable<BoundVariablesMap> = writable({});

// An undo snapshot holds the canvas's bindings: the markers rows have not
// taken yet and those the live rows hold. Restoring one puts them back as
// markers, which each row takes when it spawns.
setBindingsAccess(
  () => ({ ...get(pendingBoundVariables), ...collectBoundVariables() }),
  bindings => pendingBoundVariables.set(bindings),
);
// The pure compile/parse functions live in `compile.ts` so Node-based
// regression tests (tests/test_canvas_compile_ts.py) can import them
// without pulling in the svelte-store runtime.
import {
  compilePipelineToJSON as _compilePipelineToJSON,
  parsePipelineJSON as _parsePipelineJSON,
  type AuthoringState as _AuthoringState,
} from './compile.js';

// ---------- Re-exports from the pure compile module ----------

// Callers elsewhere in the canvas import these from `pipeline.ts`.  The
// implementations live in `./compile.ts` so a Node-based regression test
// can import them without the svelte-store runtime.
export type AuthoringState = _AuthoringState;
export const compilePipelineToJSON = _compilePipelineToJSON;
export const parsePipelineJSON = _parsePipelineJSON;

// ---------- Export (svelte-store glue) ----------

/**
 * Walk the paramEditorAggregator's children and collect any
 * `boundVariable` markers. Compile uses these to emit `{$var: name}`
 * refs in `node.params` / `param_sets[node][variant][param]`.
 *
 * The child id format (set by inspector/rowActors.ts::aggregatorIdFor) is:
 *   `${nodeId}::${paramName}${dirtyKeySuffix}::${rowId}`
 * where `rowId` is `'base'` for base rows and `v:${variantName}` for
 * variant rows. We translate to compile's key shape:
 *   - base:    `${nodeId}::${paramName}`
 *   - variant: `${nodeId}::${paramName}::${variantName}`
 */
export function collectBoundVariables(): BoundVariablesMap {
  const out: BoundVariablesMap = {};
  // Aggregator children is `Record<string, ChildActor>` — actors stored
  // directly, not wrapped in `{ actor }` — so iterate with `Object.entries`.
  const children = paramEditorAggregator.getSnapshot().context.children as
    | Record<string, { getSnapshot: () => { context: { boundVariable?: string | null } } }>
    | undefined;
  if (!children) return out;
  for (const [id, actor] of Object.entries(children)) {
    const ctx = actor.getSnapshot().context;
    const bv = ctx.boundVariable;
    if (!bv) continue;
    // id shape: `${nodeId}::${paramName}${dirtyKeySuffix}::${rowId}`.
    // Split on `::` from the right: rowId is the trailing segment.
    const idx = id.lastIndexOf('::');
    if (idx < 0) continue;
    const head = id.slice(0, idx);
    const rowId = id.slice(idx + 2);
    // `head` may carry a dirtyKeySuffix; split nodeId/paramName off the
    // first two segments. ValueList suffix shapes (e.g. per-sample tab)
    // contain `::` themselves, so reconstruct: nodeId = first segment,
    // paramName = second segment (suffix is appended to paramName, but
    // for round-trip we want the canonical paramName). We take
    // segment[0] as nodeId and segment[1] (without suffix) as paramName.
    const segs = head.split('::');
    if (segs.length < 2) continue;
    const nodeId = segs[0];
    // The paramName portion may have suffix appended. dirtyKeySuffix
    // for the per-sample-overrides tab carries `::sample::<name>` —
    // rather than parse all variants, use the simple convention that
    // segs[1] (without any further `::` decomposition) is paramName.
    const paramName = segs[1];
    if (rowId === 'base') {
      out[`${nodeId}::${paramName}`] = bv;
    } else if (rowId.startsWith('v:')) {
      const variantName = rowId.slice(2);
      out[`${nodeId}::${paramName}::${variantName}`] = bv;
    }
  }
  return out;
}

export function exportPipeline(): PipelineJSON {
  const $nodes = get(nodes);
  const $edges = get(edges);
  const $name = get(pipelineName);
  const $vars = get(pipelineVariables);
  const inputSelectorSamples = $nodes
    .filter(n => n.data.nodeType === 'input_selector')
    .flatMap(n => n.data.selectedSamples ?? []);
  const datasourceNode = $nodes.find(n => n.data.datasource);
  const samples = inputSelectorSamples.length > 0
    ? inputSelectorSamples
    : datasourceNode?.data.datasource ? [datasourceNode.data.datasource] : [];
  return compilePipelineToJSON({
    name: $name,
    nodes: $nodes,
    edges: $edges,
    samples,
    pipelineVariables: $vars,
    boundVariables: collectBoundVariables(),
  });
}

// ---------- Import / Load ----------

/** Look up a method's slot definitions from the modules store. */
function findMethodDef(moduleName: string, methodName: string): MethodDef | undefined {
  const $modules = get(modules);
  const mod = $modules.find(m => m.name === moduleName);
  // A new method's draft is not among the registered methods.
  return mod?.methods.find(m => m.name === methodName)
    ?? mod?.drafts?.find(m => m.name === methodName);
}

/** A link a load left off the canvas, with the link as the document wrote it. */
export type LeftOutLink = LeftOutLinkWords & { link: PipelineLink };

/** What a load did beyond replacing the canvas. */
export interface LoadedPipeline {
  /** The links left off the canvas, in document order; empty for most loads. */
  leftOut: LeftOutLink[];
}

/** How long the left-out notice stays: it is a few lines, and click dismisses it. */
const LEFT_OUT_NOTICE_MS = 12000;

/**
 * Replace the canvas with `pipeline`'s nodes and edges and clear the run
 * state. A link the link rule refuses is left off the canvas and named in an
 * error flash. The returned promise settles once the pipeline machine has
 * been reset, so a caller may send it the next event (Watch in canvas); it
 * resolves to what the load left out.
 */
export function loadPipeline(pipeline: PipelineJSON): Promise<LoadedPipeline> {
  newCanvasGeneration();
  if (pipeline.name) pipelineName.set(pipeline.name);
  let maxId = 0;
  const {
    nodeVariants,
    nodeSampleOverrides,
    nodeSampleVariants,
    boundVariables: parsedBindings,
    pipelineVariables: parsedVars,
  } = parsePipelineJSON(pipeline);
  // Hydrate the pipeline variables store and stash
  // per-row binding markers so freshly-spawned actors land in `bound`.
  pipelineVariables.set(parsedVars);
  pendingBoundVariables.set(parsedBindings);
  // A placed node keeps the position the document gives it; a node with
  // none (every node of a synthesized lineage) goes beside its feeder, on
  // top of no other node.
  const laidOut = placeUnplaced(pipeline.nodes, pipeline.links);
  // Each method node the canvas holds a contract for: its method's name and
  // declared inputs, which the link rule below reads.
  const contractOf = new Map<string, { method: string; inputs: string[] }>();
  const newNodes: Node<CanvasNodeData>[] = pipeline.nodes.map(pn => {
    const numId = parseInt(pn.id.replace('node_', ''));
    if (!isNaN(numId) && numId > maxId) maxId = numId;
    const nodeType = pn.type || 'method';
    const position = pn.position ?? laidOut[pn.id];

    if (nodeType === 'input_selector') {
      const fanMode = (pn as { fan_mode?: string }).fan_mode === 'in' ? 'in' : 'out';
      const declared = (pn as { keep_going?: boolean }).keep_going;
      return inputSelectorNode(pn.id, position, {
        selectedSamples: pn.samples ?? [],
        fanMode,
        // Only what the document states, so the toggle round-trips. A
        // document that names no `keep_going` loads a node with no flag,
        // exactly like a dropped one, and `compile.ts` derives it from the
        // fan mode (true for fan-out, false for fan-in, where the flag is a
        // no-op).
        keepGoing: declared !== undefined ? !!declared : undefined,
      });
    } else if (nodeType === 'run_reference') {
      // A reference node is the run it names; which outputs it offers comes
      // from the run. Seed one placeholder handle so the node renders before
      // the Inspector re-fetches the run and populates its output slots as
      // individual handles.
      return runReferenceNode(pn.id, position, pn.run_id, {
        outputs: [{ name: 'output', type: 'csv' }],
      });
    } else {
      // Method node — look up real slot definitions from the modules store,
      // falling back to one generic input and output when the method is not
      // in the registry. A pinned node draws its pinned version's contract.
      const found = findMethodDef(pn.module ?? '', pn.method);
      const methodDef = found ?? {
        name: pn.method,
        module: pn.module ?? '',
        inputs: [{ name: 'data', type: 'csv' }],
        outputs: [{ name: 'output', type: 'csv' }],
        params: [],
      };
      const node = methodNode(pn.id, position, methodDef, {
        label: pn.method || pn.id,
        paramValues: pn.params ?? {},
        datasource: pipeline.samples?.[0],
        variants: nodeVariants[pn.id],
        sampleOverrides: nodeSampleOverrides[pn.id],
        sampleVariants: nodeSampleVariants[pn.id],
        version: pn.version,
        folder: pn.folder,
      });
      // The inputs the node was built with are its contract's: those of the
      // version it runs. A method that was not found has no contract here.
      if (found) {
        contractOf.set(pn.id, {
          method: pn.module ? `${pn.module}.${pn.method}` : pn.method,
          inputs: node.data.inputs.map(s => s.name),
        });
      }
      return node;
    }
  });
  // An edge carries the name of the input it feeds, so it is drawn there,
  // the Inspector and the one-link-per-input rule see it there, and a save
  // writes it. A link the rule refuses (it names no input into a method with
  // several inputs or none, or it names an end twice and differently) gets
  // no edge: nothing is drawn at an input nobody chose. A link into a system
  // node, or into a method the canvas holds no contract for, is outside the
  // rule and keeps the input the document names, if any.
  const labelOf = new Map(newNodes.map(n => [n.id, n.data.label || n.id]));
  const newEdges: Edge[] = [];
  const leftOut: LeftOutLink[] = [];
  pipeline.links.forEach((ln, i) => {
    const leave = (rest: Pick<LeftOutLink, 'why' | 'method' | 'inputs' | 'names'>) => leftOut.push({
      link: ln,
      source: labelOf.get(ln.source) ?? ln.source,
      target: labelOf.get(ln.target) ?? ln.target,
      ...rest,
    });
    const output = linkEndName(ln, 'output');
    if (output.twice) {
      leave({ why: 'output-named-twice', names: output.twice });
      return;
    }
    const named = linkEndName(ln, 'input');
    if (named.twice) {
      leave({ why: 'input-named-twice', names: named.twice });
      return;
    }
    let targetHandle = named.name;
    const contract = contractOf.get(ln.target);
    if (contract) {
      const answer = linkTargetInput(ln, contract.inputs);
      if (answer.refused) {
        leave({ why: answer.refused, method: contract.method, inputs: contract.inputs });
        return;
      }
      targetHandle = answer.input;
    }
    newEdges.push({
      id: `e_${i}`,
      type: 'deletable',
      source: ln.source,
      target: ln.target,
      sourceHandle: output.name,
      targetHandle,
    });
  });
  resetNodeCounter(maxId);
  nodes.set(newNodes);
  edges.set(newEdges);
  // The notice is raised once the load has settled, so it is the message
  // that stays: a caller's own "Loaded …" flash, shown as this function
  // returns, does not replace it.
  return clearRunState().then(() => {
    if (leftOut.length > 0) showFlash(leftOutNotice(leftOut), 'error', LEFT_OUT_NOTICE_MS);
    return { leftOut };
  });
}

// ---------- The one load entry, and Tidy ----------

/**
 * The pipeline the canvas is running or watching, if it is still running.
 *
 * The canvas's pipeline machine knows its own run (a run the canvas started,
 * or one it watches); otherwise the canvas's pipeline id is looked up among
 * History's runs.
 *
 * Returns:
 *     The pipeline's id and a name to show for it, or null when the
 *     canvas's pipeline is not running.
 */
export function runningOnCanvas(): RunningPipeline | null {
  const rs = get(runState);
  const id = rs.running && rs.jobId ? rs.jobId : runningPipelineId(get(canvasPipelineId));
  if (!id) return null;
  return { pipelineId: id, label: get(pipelineName) || id };
}

/**
 * Replace the canvas with `pipeline`, as one undo step.
 *
 * Every load goes through here: Import, Open in Canvas, Open lineage, Watch
 * in Canvas, the demo load and an agent's draw. The step is recorded before
 * the canvas changes, so one Ctrl+Z brings back what was there, name,
 * variables and bindings included. A load over a pipeline that is still
 * running is allowed: the pipeline keeps running, and the still-running
 * notice names it, with Watch in Canvas and Ctrl+Z as the ways back. The
 * caller asks the user first (`confirmReplaceIfDirty`) where it should.
 *
 * Args:
 *     pipeline: The document to put on the canvas.
 *
 * Returns:
 *     What `loadPipeline` returns: it settles once the run state is reset.
 */
export function loadIntoCanvas(pipeline: PipelineJSON): Promise<LoadedPipeline> {
  const running = runningOnCanvas();
  pushState();
  const loading = loadPipeline(pipeline);
  stillRunningNotice.set(running);
  return loading;
}

/**
 * Lay out every node on the canvas by depth, as one undo step.
 *
 * Every node takes the column of its depth, left to right in pipeline order,
 * whatever position it had. An empty canvas records no step.
 *
 * Returns:
 *     Whether anything was laid out.
 */
export function tidyCanvas(): boolean {
  const $nodes = get(nodes);
  if ($nodes.length === 0) return false;
  pushState();
  const laidOut = layoutByDepth($nodes.map(n => ({ id: n.id })), get(edges));
  nodes.set($nodes.map(n => ({ ...n, position: laidOut[n.id] })));
  return true;
}

// ---------- Load-in-Canvas gates (Actions 1, 2, 3) ----------

import type { Node as XYNode } from '@xyflow/svelte';
import { runningPipelineId } from '../history/historyStore.js';
import { confirmDialogState, stillRunningNotice, type RunningPipeline } from '../shared/uiState.js';

/**
 * Confirm-on-dirty gate: if the canvas has any nodes, ask the user
 * to confirm before replacing. Resolves to true to proceed, false to cancel.
 *
 * Drives the styled ``ConfirmDialog.svelte`` via the ``confirmDialogState``
 * singleton hosted in ``App.svelte``. The promise resolves when the user
 * clicks Cancel or Discard-and-load.
 */
export function confirmReplaceIfDirty(targetName: string): Promise<boolean> {
  const $nodes = get(nodes);
  if ($nodes.length === 0) return Promise.resolve(true);
  const $name = get(pipelineName);
  return new Promise<boolean>(resolve => {
    confirmDialogState.set({
      variant: 'dirty-confirm',
      currentName: $name || 'your canvas',
      targetName,
      resolve: (proceed: boolean) => {
        confirmDialogState.set(null);
        resolve(proceed);
      },
    });
  });
}

/**
 * Action 3: graft a ``run_reference`` node onto the current canvas at
 * right-of-selected (or origin if no selection). Does NOT call
 * ``loadPipeline`` — a graft adds to the canvas rather than replacing it,
 * so existing run state is preserved.
 *
 * Returns the new node's id so the caller (RunDetailPanel) can wire the
 * GraftToast's "Jump to node" action.
 */
export function graftRunReference(runId: string): string {
  const $nodes = get(nodes);
  const selected = $nodes.find(n => n.selected);
  const basePos = selected?.position ?? { x: 80, y: 80 };
  // Right-of-selected with a small horizontal offset.
  const position = { x: basePos.x + 220, y: basePos.y };

  const newId = `node_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
  const newNode = runReferenceNode(newId, position, runId);

  nodes.update(ns => [...ns, newNode]);
  return newId;
}

// ---------- Run (thin façade — delegates to pipelineRunActor) ----------

/**
 * Thin façade for `DevToolbar` and any other call site that wants a
 * single function to kick off a run. The
 * actual lifecycle (validate, submit, poll, fan-out events to per-node
 * actors) lives in `machines/` — see `services.ts::submitPipeline` and
 * `services.ts::pollNodeStatus`.
 */
export function runPipeline(): void {
  const pipeline = exportPipeline();
  dispatchRun(pipeline);
}
