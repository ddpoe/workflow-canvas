/**
 * How the Inspector shows a draft-mode step whose draft's results were
 * cleared after its pipeline ran (decisions::d-6).
 *
 * The Output tab says so in a plain neutral notice, with the reason when
 * the record gave one, and shows no log: no Connecting badge, no stream
 * opened, no error box, no cancellation banner. A node can read `cleared`
 * with no run actor behind it (undo and redo bring the node's data back,
 * not its actor): the notice then reads from the node's data, and with no
 * reason at hand it says only that the results were cleared.
 *
 * The node's run actor is a real one, put into `cleared` by the RESTORE the
 * pipeline machine sends it; `pipelineRunActor`'s snapshot hands it to the
 * panel. `EventSource` is faked to count streams opened.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, fireEvent, cleanup, waitFor } from '@testing-library/svelte';
import { createActor } from 'xstate';
import InspectorPanel from '../InspectorPanel.svelte';
import { nodes, edges, selectedNodeId, modules, samples } from '../../builder/stores';
import { pipelineRunActor } from '../../machines/root.js';
import { makeNodeRunMachine } from '../../machines/nodeRun.machine';
import type { NodeRunActor } from '../../machines/nodeRun.machine';
import type { Node } from '@xyflow/svelte';
import type { CanvasNodeData, ModuleDef } from '../../shared/types';

const REASON = 'the label draft was edited';

const CONTRACT: ModuleDef = {
  name: 'mod_a',
  methods: [{
    name: 'm_a', module: 'mod_a',
    inputs: [{ name: 'data', type: 'csv' }],
    outputs: [{ name: 'output', type: 'csv' }],
    params: [],
  }],
};

function clearedNode(id: string, clearedReason?: string): Node<CanvasNodeData> {
  return {
    id, type: 'custom', position: { x: 0, y: 0 },
    data: {
      label: 'm_a', method: 'm_a', module: 'mod_a',
      inputs: CONTRACT.methods[0].inputs, outputs: CONTRACT.methods[0].outputs,
      params: [], paramValues: {},
      runStatus: 'cleared', clearedReason, expanded: false, nodeType: 'method',
    } as CanvasNodeData,
  };
}

/** Hand the panel `refs` as the pipeline machine's node actors. */
function withNodeRefs(refs: Record<string, NodeRunActor>): void {
  const real = pipelineRunActor.getSnapshot.bind(pipelineRunActor);
  vi.spyOn(pipelineRunActor, 'getSnapshot').mockImplementation(() => {
    const snap = real();
    return { ...snap, context: { ...snap.context, nodeRefs: refs } };
  });
}

let streamsOpened: string[];

class FakeEventSource {
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) { streamsOpened.push(url); }
  close(): void {}
}

beforeEach(() => {
  streamsOpened = [];
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, json: async () => null })));
  vi.stubGlobal('EventSource', FakeEventSource);
  edges.set([]);
  samples.set([]);
  modules.set([CONTRACT]);
  selectedNodeId.set('node_m');
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function tab(container: HTMLElement, name: string): HTMLButtonElement {
  return [...container.querySelectorAll('.tabs .tab')]
    .find(b => (b.textContent ?? '').startsWith(name)) as HTMLButtonElement;
}

const words = (el: Element | null) => (el?.textContent ?? '').replace(/\s+/g, ' ').trim();

/** Render the panel and open the Output tab. */
async function openOutput() {
  const view = render(InspectorPanel);
  await waitFor(() => expect(tab(view.container, 'Output')).toBeDefined());
  await fireEvent.click(tab(view.container, 'Output'));
  return view;
}

/** Nothing of a run's log or outcome shows. */
function expectNoLog(view: Awaited<ReturnType<typeof openOutput>>): void {
  expect(view.queryByTestId('log-pane')).toBeNull();
  expect(view.queryByText(/Connecting/)).toBeNull();
  expect(view.queryByTestId('node-error-box')).toBeNull();
  expect(view.container.querySelector('.causality-banner')).toBeNull();
  expect(view.queryByText(/Run this pipeline to see output/)).toBeNull();
  expect(streamsOpened).toEqual([]);
}

describe('the Inspector on a cleared draft-mode step', () => {
  it('the Output tab states the reason in a neutral notice and opens no log', async () => {
    nodes.set([clearedNode('node_m', REASON)]);
    const actor = createActor(makeNodeRunMachine(), { input: { nodeId: 'node_m' } });
    actor.start();
    actor.send({ type: 'RESTORE', outcome: { type: 'CLEARED', clearedReason: REASON } });
    expect(actor.getSnapshot().value).toBe('cleared');
    withNodeRefs({ node_m: actor });

    const view = await openOutput();
    const notice = view.getByTestId('cleared-notice');
    expect(words(notice)).toBe(`This step's draft results were cleared: ${REASON}.`);
    expect(tab(view.container, 'Output').textContent).toBe('Output');
    expectNoLog(view);
  });

  it('with no run actor behind it (after undo and redo), reads the node and says only that the results were cleared', async () => {
    nodes.set([clearedNode('node_m')]);
    withNodeRefs({});

    const view = await openOutput();
    expect(words(view.getByTestId('cleared-notice'))).toBe("This step's draft results were cleared.");
    expectNoLog(view);
  });

  it('with no run actor, the reason the node still carries is stated', async () => {
    nodes.set([clearedNode('node_m', REASON)]);
    withNodeRefs({});

    const view = await openOutput();
    expect(words(view.getByTestId('cleared-notice'))).toBe(`This step's draft results were cleared: ${REASON}.`);
    expectNoLog(view);
  });
});
