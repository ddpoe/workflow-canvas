/**
 * Vitest suite for the load-in-canvas reload gates and graft helper.
 * Behavior-first per project test policy.
 *
 *   - confirmReplaceIfDirty: empty canvas → resolves without prompting.
 *   - loadIntoCanvas: a load over a running or pending pipeline loads and
 *     names it in the still-running notice; the load is one undo step.
 *   - graftRunReference: appends a run_reference node to `nodes` with the
 *     run-reference shape, leaves existing nodes intact, does NOT
 *     replace the canvas (no clearRunState side-effect).
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { get } from 'svelte/store';
import { nodes, pipelineName } from '../stores';
import { runs } from '../../history/historyStore';
import { confirmDialogState, centerOnNodeRequest, graftToastState, stillRunningNotice } from '../../shared/uiState';
import {
  confirmReplaceIfDirty,
  graftRunReference,
  canvasPipelineId,
  loadPipeline,
  loadIntoCanvas,
  runningOnCanvas,
} from '../pipeline';
import { COLUMN_GAP } from '../layout';
import { canUndo, undo } from '../undo';
import type { PipelineJSON } from '../../shared/types';
import type { WfcRun } from '../../history/historyApi';
import type { Node } from '@xyflow/svelte';
import type { CanvasNodeData } from '../../shared/types';

function mkRun(partial: Partial<WfcRun>): WfcRun {
  return {
    id: partial.id ?? 'r1',
    module: 'm',
    method: 'method',
    version: 1,
    versionIdentity: null,
    timestamp: 1,
    duration: 0,
    status: 'success',
    inputs: {},
    outputs: {},
    outputAvailability: {},
    metrics: {},
    dataSource: 'sample_a',
    parentRunIds: [],
    upstreamRunIds: [],
    parents: [],
    codeFingerprint: null,
    envName: null,
    envFingerprint: null,
    gitCommit: null,
    wfcVersion: null,
    pipelineDocHash: null,
    keyedUnderEarlierRule: false,
    paramsHash: null,
    inputsHash: null,
    paramTypes: {},
    experimentId: 'e',
    runName: 'pip/run',
    nid: 'v1',
    user: 'u',
    favorite: false,
    pipelineId: null,
    scriptPath: null,
    ...partial,
  };
}

function mkNode(id: string): Node<CanvasNodeData> {
  return {
    id,
    type: 'custom',
    position: { x: 0, y: 0 },
    data: {
      label: id,
      method: 'm',
      module: 'mod',
      inputs: [],
      outputs: [{ name: 'out', type: 'csv' }],
      params: [],
      paramValues: {},
      runStatus: 'idle',
      expanded: false,
      nodeType: 'method',
    },
  };
}

beforeEach(() => {
  nodes.set([]);
  runs.set([]);
  pipelineName.set('My Pipeline');
  canvasPipelineId.set(null);
});

describe('confirmReplaceIfDirty', () => {
  it('resolves true immediately when canvas is empty (no dialog opened)', async () => {
    nodes.set([]);
    confirmDialogState.set(null);
    const result = await confirmReplaceIfDirty('target_pipeline');
    expect(result).toBe(true);
    expect(get(confirmDialogState)).toBeNull(); // dialog never opened
  });

  it('opens the dirty-confirm dialog when canvas has nodes; resolves to user choice', async () => {
    nodes.set([mkNode('node_1')]);
    confirmDialogState.set(null);

    // Resolve the dialog with `true` (Discard-and-load).
    const proceedPromise = confirmReplaceIfDirty('target_pipeline');
    const req = get(confirmDialogState);
    expect(req).not.toBeNull();
    expect(req!.variant).toBe('dirty-confirm');
    expect(req!.targetName).toBe('target_pipeline');
    req!.resolve(true);
    expect(await proceedPromise).toBe(true);
    expect(get(confirmDialogState)).toBeNull(); // cleared after resolve

    // And again with Cancel.
    const cancelPromise = confirmReplaceIfDirty('target_pipeline');
    get(confirmDialogState)!.resolve(false);
    expect(await cancelPromise).toBe(false);
  });
});

// A load over a pipeline that is still running is never refused: it loads,
// and the still-running notice names the pipeline that keeps running.
describe('a load over a running pipeline (loadIntoCanvas)', () => {
  const DOC = {
    name: 'next', samples: [], links: [],
    nodes: [{ id: 'node_9', type: 'method', method: 'm', module: 'mod', params: {} }],
  } as unknown as PipelineJSON;

  beforeEach(() => stillRunningNotice.set(null));

  it('loads, asks nothing, and names the running pipeline in the notice', async () => {
    runs.set([mkRun({ id: 'r1', pipelineId: 'p1', status: 'running' })]);
    canvasPipelineId.set('p1');
    pipelineName.set('first');
    nodes.set([mkNode('node_1')]);
    confirmDialogState.set(null);

    await loadIntoCanvas(DOC);

    expect(get(nodes).map(n => n.id)).toEqual(['node_9']);
    expect(get(confirmDialogState)).toBeNull();
    expect(get(stillRunningNotice)).toEqual({ pipelineId: 'p1', label: 'first' });
  });

  it('counts a pending run as running', async () => {
    runs.set([mkRun({ id: 'r1', pipelineId: 'p1', status: 'pending' })]);
    canvasPipelineId.set('p1');
    await loadIntoCanvas(DOC);
    expect(get(stillRunningNotice)?.pipelineId).toBe('p1');
  });

  it('shows no notice when the canvas pipeline has ended, is another one, or there is none', async () => {
    runs.set([
      mkRun({ id: 'r1', pipelineId: 'p1', status: 'success' }),
      mkRun({ id: 'r2', pipelineId: 'p1', status: 'failed' }),
      mkRun({ id: 'r3', pipelineId: 'p_other', status: 'running' }),
    ]);
    for (const pid of ['p1', 'p_target', null]) {
      canvasPipelineId.set(pid);
      await loadIntoCanvas(DOC);
      expect(get(stillRunningNotice)).toBeNull();
    }
  });

  it('is one undo step that gives back the canvas it replaced', async () => {
    while (canUndo()) undo();
    pipelineName.set('first');
    nodes.set([mkNode('node_1')]);
    await loadIntoCanvas(DOC);
    expect(get(pipelineName)).toBe('next');
    undo();
    expect(get(nodes).map(n => n.id)).toEqual(['node_1']);
    expect(get(pipelineName)).toBe('first');
    expect(canUndo()).toBe(false);
  });

  it('Ctrl+Z gives back the canvas\'s pipeline id, so a later load still names the pipeline that runs', async () => {
    while (canUndo()) undo();
    runs.set([mkRun({ id: 'r1', pipelineId: 'p1', status: 'running' })]);
    canvasPipelineId.set('p1');
    pipelineName.set('first');
    nodes.set([mkNode('node_1')]);
    // Open in Canvas over it: the canvas takes on the opened pipeline's id.
    await loadIntoCanvas(DOC);
    canvasPipelineId.set('p_done');

    undo();
    expect(get(canvasPipelineId)).toBe('p1');
    stillRunningNotice.set(null);
    await loadIntoCanvas(DOC);
    expect(get(stillRunningNotice)).toEqual({ pipelineId: 'p1', label: 'first' });
  });
});

describe('graftRunReference', () => {
  it('appends a run_reference node carrying the runId, leaving existing nodes untouched', () => {
    nodes.set([mkNode('existing_node')]);
    const newId = graftRunReference('r_42');
    const $nodes = get(nodes);
    expect($nodes).toHaveLength(2);
    expect($nodes[0].id).toBe('existing_node');
    const grafted = $nodes.find(n => n.id === newId);
    expect(grafted).toBeDefined();
    expect(grafted!.data.nodeType).toBe('run_reference');
    expect(grafted!.data.selectedRunId).toBe('r_42');
    // A run reference runs no method, so the graft leaves `method` blank.
    expect(grafted!.data.method).toBe('');
  });

  it('does NOT call clearRunState (graft is additive, not replace)', () => {
    nodes.set([mkNode('existing')]);
    // Set a marker on the existing node to verify it survives.
    nodes.update(ns => {
      ns[0].data.runStatus = 'completed';
      return [...ns];
    });
    graftRunReference('r_99');
    const $nodes = get(nodes);
    const existing = $nodes.find(n => n.id === 'existing');
    expect(existing!.data.runStatus).toBe('completed');
  });
});

describe('canvasPipelineId store', () => {
  // The store is the single source of truth for "what pipeline did the
  // user just submit/load into THIS canvas?". `runningOnCanvas`, which
  // decides the still-running notice, is scoped to its value:

  it('starts null on a fresh canvas', () => {
    expect(get(canvasPipelineId)).toBeNull();
  });

  it('runningOnCanvas reads the canvas pipeline id: running only when that pipeline runs', () => {
    runs.set([mkRun({ id: 'r1', pipelineId: 'p_running', status: 'running' })]);
    canvasPipelineId.set('p_running');
    expect(runningOnCanvas()?.pipelineId).toBe('p_running');
    canvasPipelineId.set('p_canvas');
    expect(runningOnCanvas()).toBeNull();
    canvasPipelineId.set(null);
    expect(runningOnCanvas()).toBeNull();
  });
});

describe('loadPipeline positions', () => {
  it('keeps a placed node where the document put it and puts an unplaced one beside its feeder', () => {
    const doc = {
      name: 'lineage_1',
      nodes: [
        { id: 'node_sel', type: 'input_selector', method: '', params: {}, samples: ['s1'], position: { x: 5, y: 7 } },
        { id: 'node_seg', type: 'method', method: 'segment', module: 'seg', params: {} },
      ],
      links: [{ source: 'node_sel', target: 'node_seg', sourceHandle: 'output', targetHandle: null }],
      samples: ['s1'],
    } as unknown as PipelineJSON;

    loadPipeline(doc);

    const byId = Object.fromEntries(get(nodes).map(n => [n.id, n.position]));
    expect(byId.node_sel).toEqual({ x: 5, y: 7 });
    expect(byId.node_seg).toEqual({ x: 5 + COLUMN_GAP, y: 7 });
  });
});

describe('GraftToast [Jump to node] bridge', () => {
  // The toast's onJump callback is constructed in CanvasActions.svelte; the
  // logic under test is "selecting + center-request happen together". We
  // re-create the same callback shape here to lock the contract: selection
  // mutates the matching node, and centerOnNodeRequest receives the new id.
  it('selects the grafted node AND publishes a center-on-node request', () => {
    nodes.set([mkNode('existing'), mkNode('to_jump')]);
    centerOnNodeRequest.set(null);
    graftToastState.set(null);

    const newNodeId = 'to_jump';
    // Same shape as CanvasActions.handleReferenceInCanvas constructs.
    const onJump = () => {
      nodes.update(ns => ns.map(n => ({ ...n, selected: n.id === newNodeId })));
      centerOnNodeRequest.set(newNodeId);
      graftToastState.set(null);
    };
    onJump();

    const $nodes = get(nodes);
    expect($nodes.find(n => n.id === 'to_jump')!.selected).toBe(true);
    expect($nodes.find(n => n.id === 'existing')!.selected).toBe(false);
    expect(get(centerOnNodeRequest)).toBe('to_jump');
  });
});
