/**
 * How the Inspector shows a method node whose last run failed.
 *
 * A red box above the Config / Output tabs, so it reads the same on both:
 * "This step failed", the run's message cut to two lines, and a See output
 * pill that opens the Output tab. The Output tab's label carries a ✗, and
 * the tab shows the log once: the traceback is the log's stderr, never a
 * second box under it. A cancelled node has its grey banner in the same
 * place and a grey square on the Output tab's label.
 *
 * The node's run actor is the one boundary faked: `pipelineRunActor`'s
 * snapshot hands the panel a child in its `failed` state, as the real actor
 * tree does after a RUN_FAILED. The persisted log arrives over a faked
 * `EventSource`.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, fireEvent, cleanup, waitFor, within } from '@testing-library/svelte';
import { createActor } from 'xstate';
import { get } from 'svelte/store';
import InspectorPanel from '../InspectorPanel.svelte';
import { nodes, edges, selectedNodeId, modules, samples } from '../../builder/stores';
import { pipelineRunActor } from '../../machines/root.js';
import { makeNodeRunMachine } from '../../machines/nodeRun.machine';
import type { NodeRunActor, NodeRunEvent } from '../../machines/nodeRun.machine';
import { runStatusToNodeState } from '../../machines/services';
import { NO_REMOTE_PUSH } from '../../__fixtures__/timelines';
import { cancelReasonText } from '../../history/historyUtils';
import { selectRun, selectedRunId } from '../../history/historyStore';
import { tabRequest } from '../../shared/uiState';
import type { Node } from '@xyflow/svelte';
import type { CanvasNodeData, ModuleDef } from '../../shared/types';

const MESSAGE = "KeyError: 'gene_symbol'";

const CONTRACT: ModuleDef = {
  name: 'mod_a',
  methods: [{
    name: 'm_a', module: 'mod_a',
    inputs: [{ name: 'data', type: 'csv' }],
    outputs: [{ name: 'output', type: 'csv' }],
    params: [{ name: 'alpha', type: 'int', contractType: 'int', required: false, default: 1 }],
  }],
};

function methodNode(id: string): Node<CanvasNodeData> {
  return {
    id, type: 'custom', position: { x: 0, y: 0 },
    data: {
      label: 'm_a', method: 'm_a', module: 'mod_a',
      inputs: CONTRACT.methods[0].inputs, outputs: CONTRACT.methods[0].outputs,
      params: CONTRACT.methods[0].params, paramValues: {},
      runStatus: 'failed', expanded: false, nodeType: 'method',
    } as CanvasNodeData,
  };
}

/**
 * Hand the panel `child` as the node's run actor. The fake carries only
 * what the panel reads from a node run actor (`getSnapshot()`'s value,
 * context, children and `matches`), so it is not a whole actor: the one
 * cast through `unknown` is where the fake stands in for the real one.
 */
function withNodeRef(nodeId: string, child: { getSnapshot: () => object }): void {
  const real = pipelineRunActor.getSnapshot.bind(pipelineRunActor);
  const ref = child as unknown as NodeRunActor;
  vi.spyOn(pipelineRunActor, 'getSnapshot').mockImplementation(() => {
    const snap = real();
    return { ...snap, context: { ...snap.context, nodeRefs: { [nodeId]: ref } } };
  });
}

/** The node's run actor, as the actor tree holds it after a failed run. */
function failNode(nodeId: string, message: string | null = MESSAGE): void {
  withNodeRef(nodeId, {
    getSnapshot: () => ({
      value: 'failed',
      context: { runId: '41', error_message: message ?? undefined },
      children: {},
      matches: (state: unknown) => state === 'failed',
    }),
  });
}

class FakeEventSource {
  static last: FakeEventSource | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public url: string) { FakeEventSource.last = this; }
  push(frame: object): void { this.onmessage?.({ data: JSON.stringify(frame) }); }
  close(): void {}
}

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, json: async () => null })));
  vi.stubGlobal('EventSource', FakeEventSource);
  nodes.set([methodNode('node_m')]);
  edges.set([]);
  samples.set([]);
  modules.set([CONTRACT]);
  selectedNodeId.set('node_m');
  failNode('node_m');
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  FakeEventSource.last = null;
});

function tab(container: HTMLElement, name: string): HTMLButtonElement {
  return [...container.querySelectorAll('.tabs .tab')]
    .find(b => (b.textContent ?? '').startsWith(name)) as HTMLButtonElement;
}

describe('the Inspector on a failed method node', () => {
  it('shows the failure above the tabs with the message and See output, no expand', async () => {
    const view = render(InspectorPanel);
    const box = await view.findByTestId('node-error-box');
    expect(box.textContent).toContain('This step failed');
    expect(box.textContent).toContain(MESSAGE);
    expect(view.queryByText(/Show full error/)).toBeNull();
    expect(tab(view.container, 'Output').textContent).toContain('✗');
  });

  it('See output opens the Output tab and the box stays', async () => {
    const view = render(InspectorPanel);
    await fireEvent.click(await view.findByRole('button', { name: /See output/ }));
    expect(tab(view.container, 'Output').classList.contains('active')).toBe(true);
    expect(view.getByTestId('node-error-box')).toBeTruthy();
  });

  it('the Output tab shows the traceback once, in the log', async () => {
    const view = render(InspectorPanel);
    await fireEvent.click(tab(await waitFor(() => {
      const t = tab(view.container, 'Output');
      expect(t).toBeDefined();
      return view.container;
    }), 'Output'));
    await waitFor(() => expect(FakeEventSource.last).not.toBeNull());
    FakeEventSource.last!.push({ type: 'stderr', data: 'Traceback (most recent call last):' });
    FakeEventSource.last!.push({ type: 'stderr', data: MESSAGE });
    FakeEventSource.last!.push({ type: 'terminal', status: 'failed', error_message: MESSAGE, error_traceback: `Traceback (most recent call last):\n${MESSAGE}` });

    const pane = await view.findByTestId('log-pane');
    expect(pane.textContent).toContain('Traceback (most recent call last)');
    const tracebacks = (view.container.textContent ?? '').split('Traceback (most recent call last)').length - 1;
    expect(tracebacks).toBe(1);
  });

  it('a node that failed with no message still shows the box and the ✗', async () => {
    vi.restoreAllMocks();
    failNode('node_m', null);
    const view = render(InspectorPanel);
    const box = await view.findByTestId('node-error-box');
    expect(box.textContent).toContain('This step failed');
    expect(box.querySelector('.err-box-msg')).toBeNull();
    expect(tab(view.container, 'Output').textContent).toContain('✗');
  });

  it('a run that wrote no output shows the traceback its ending carried', async () => {
    const view = render(InspectorPanel);
    await fireEvent.click(await view.findByRole('button', { name: /See output/ }));
    await waitFor(() => expect(FakeEventSource.last).not.toBeNull());
    FakeEventSource.last!.push({
      type: 'terminal', status: 'failed', error_message: 'could not start the step log',
      error_traceback: 'Traceback (most recent call last):\n  File "dispatch.py", line 646\nOSError: disk full',
    });
    const pane = await view.findByTestId('log-pane');
    expect(pane.textContent).toContain('OSError: disk full');
    expect(view.queryByText('No output captured.')).toBeNull();
  });
});

describe('the Inspector on a running method node', () => {
  it('a live stream that drops says Connection lost in the log bar', async () => {
    vi.restoreAllMocks();
    // The streaming machine ends a lost connection as `failed` with its own
    // terminal error text (streaming.machine.ts).
    const streaming = {
      getSnapshot: () => ({
        value: 'failed',
        context: { lines: [{ kind: 'stdout', line: 'tick 1' }], terminalStatus: 'failed', terminalError: 'Connection lost', terminalTraceback: null },
      }),
      subscribe: () => ({ unsubscribe() {} }),
    };
    withNodeRef('node_m', {
      getSnapshot: () => ({
        value: 'running', context: { runId: '41' }, children: { streaming },
        matches: () => false,
      }),
    });
    const view = render(InspectorPanel);
    await waitFor(() => expect(tab(view.container, 'Output')).toBeDefined());
    await fireEvent.click(tab(view.container, 'Output'));
    expect((await view.findByTestId('log-note')).textContent).toBe('Connection lost');
    expect(view.queryByTestId('node-error-box')).toBeNull();   // running, not failed
  });
});

/**
 * A cancelled node's banner sits above the Config / Output tabs, where a
 * failed node's box sits, and says what History says for the same reason:
 * both read `cancelReasonText`. The Output tab's label carries a grey
 * square. The node's run actor here is a real one, sent the event the
 * poller sends for that reason.
 */
describe('the Inspector on a node cancelled before it ran', () => {
  /** Render the panel, as it opens, on a node whose run actor took `event`. */
  async function bannerAfter(event: NodeRunEvent) {
    vi.restoreAllMocks();
    const actor = createActor(makeNodeRunMachine(), { input: { nodeId: 'node_m' } });
    actor.start();
    actor.send(event);
    withNodeRef('node_m', actor);
    const view = render(InspectorPanel);
    await waitFor(() => expect(tab(view.container, 'Output')).toBeDefined());
    const banner = await waitFor(() => {
      const el = view.container.querySelector('.causality-banner');
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });
    return { view, banner };
  }

  const words = (el: HTMLElement) => (el.textContent ?? '').replace(/\s+/g, ' ').trim();
  const said = (cancelReason: string | null) => cancelReasonText({
    cancelReason, cancelledDueToRunId: null, cancelledDueToMethod: null, cancelledDueToSample: null,
  }).text;
  const banners = (container: HTMLElement) => container.querySelectorAll('.causality-banner');
  /** `el` comes before the tab strip in the panel. */
  const aboveTabs = (container: HTMLElement, el: HTMLElement) => Boolean(
    el.compareDocumentPosition(container.querySelector('.tabs')!) & Node.DOCUMENT_POSITION_FOLLOWING);

  it.each<[string | null, NodeRunEvent]>([
    ['user', { type: 'USER_STOP' }],
    ['not_run', { type: 'NOT_RUN' }],
    ['interrupted', { type: 'INTERRUPTED' }],
    ['engine_failed', { type: 'ENGINE_FAILED' }],
    ['quota_exceeded', { type: 'CANCELLED', cancelReason: 'quota_exceeded' }],
    [null, { type: 'CANCELLED' }],
  ])('says History\'s sentence for the reason %s above the tabs, on Config as on Output', async (reason, event) => {
    const { view, banner } = await bannerAfter(event);
    expect(tab(view.container, 'Config').classList.contains('active')).toBe(true);
    expect(words(banner)).toBe(said(reason));
    expect(aboveTabs(view.container, banner)).toBe(true);
    expect(view.queryByTestId('node-error-box')).toBeNull();

    await fireEvent.click(tab(view.container, 'Output'));
    expect(tab(view.container, 'Output').classList.contains('active')).toBe(true);
    expect(banners(view.container)).toHaveLength(1);
    expect(words(banners(view.container)[0] as HTMLElement)).toBe(said(reason));
    expect(aboveTabs(view.container, banners(view.container)[0] as HTMLElement)).toBe(true);
  });

  it('the Output tab says the node did not run, with no log box and no prompt to run', async () => {
    const { view } = await bannerAfter({ type: 'NOT_RUN' });
    await fireEvent.click(tab(view.container, 'Output'));
    expect(words(view.container.querySelector('.output-empty') as HTMLElement))
      .toBe('No output: this node did not run.');
    expect(view.queryByTestId('log-pane')).toBeNull();
    expect(view.queryByText(/Run this pipeline to see output/)).toBeNull();
  });

  it('a cancelled node that started keeps its reason above the tabs and its log in Output', async () => {
    vi.restoreAllMocks();
    withNodeRef('node_m', {
      getSnapshot: () => ({
        value: { cancelled: 'becauseUser' }, context: { runId: '41' }, children: {},
        matches: () => false,
      }),
    });
    const view = render(InspectorPanel);
    await waitFor(() => expect(banners(view.container)).toHaveLength(1));
    await fireEvent.click(tab(view.container, 'Output'));
    await waitFor(() => expect(FakeEventSource.last).not.toBeNull());
    FakeEventSource.last!.push({ type: 'stdout', data: 'tick 1' });
    FakeEventSource.last!.push({ type: 'terminal', status: 'cancelled' });
    expect((await view.findByTestId('log-pane')).textContent).toContain('tick 1');
    expect(banners(view.container)).toHaveLength(1);
    expect(words(banners(view.container)[0] as HTMLElement)).toBe(said('user'));
    expect(view.queryByText('No output: this node did not run.')).toBeNull();
  });

  it('a node first seen as cancelled shows the output of the started run its cancel event names', async () => {
    const { view } = await bannerAfter({ type: 'USER_STOP', runId: '57' });
    await fireEvent.click(tab(view.container, 'Output'));
    await waitFor(() => expect(FakeEventSource.last).not.toBeNull());
    FakeEventSource.last!.push({ type: 'stdout', data: 'sample one done' });
    FakeEventSource.last!.push({ type: 'terminal', status: 'success' });
    expect((await view.findByTestId('log-pane')).textContent).toContain('sample one done');
    expect(view.container.querySelector('.output-run-id')?.textContent).toBe('#57');
    expect(view.queryByText('No output: this node did not run.')).toBeNull();
  });

  it('a node whose cancel event names no started run says it did not run', async () => {
    const { view } = await bannerAfter({ type: 'USER_STOP' });
    await fireEvent.click(tab(view.container, 'Output'));
    expect(words(view.container.querySelector('.output-empty') as HTMLElement))
      .toBe('No output: this node did not run.');
    expect(view.queryByTestId('log-pane')).toBeNull();
  });

  it('the Output tab reads "Output (failed)" and "Output (cancelled)" to a screen reader', async () => {
    const read = (el: HTMLElement) => Array.from(el.childNodes)
      .filter(n => !(n instanceof HTMLElement && n.getAttribute('aria-hidden') === 'true'))
      .map(n => n.textContent).join('');
    const cancelled = await bannerAfter({ type: 'USER_STOP' });
    expect(read(tab(cancelled.view.container, 'Output'))).toBe('Output (cancelled)');
    cancelled.view.unmount();

    vi.restoreAllMocks();
    const actor = createActor(makeNodeRunMachine(), { input: { nodeId: 'node_m' } });
    actor.start();
    actor.send({ type: 'RUN', jobId: 'job-1' });
    actor.send({ type: 'HEARTBEAT', runId: '58' });
    actor.send({ type: 'RUN_FAILED', error_message: 'boom' });
    withNodeRef('node_m', actor);
    const failed = render(InspectorPanel);
    await waitFor(() => expect(failed.queryByTestId('node-error-box')).not.toBeNull());
    expect(read(tab(failed.container, 'Output'))).toBe('Output (failed)');
  });

  it('the Output tab is marked cancelled for a cancelled node, failed for a failed one, and bare for a completed one', async () => {
    const cancelled = await bannerAfter({ type: 'USER_STOP' });
    const cancelledTab = tab(cancelled.view.container, 'Output');
    const square = cancelledTab.querySelector('[aria-hidden="true"]') as HTMLElement;
    expect(cancelledTab.querySelectorAll('[aria-hidden="true"]')).toHaveLength(1);
    expect(square.textContent).toBe('■');
    expect(cancelledTab.querySelector('.sr-only')!.textContent).toBe(' (cancelled)');
    expect(cancelledTab.textContent).toBe('Output■ (cancelled)');
    cleanup();

    vi.restoreAllMocks();
    failNode('node_m');
    const failed = render(InspectorPanel);
    await failed.findByTestId('node-error-box');
    const failedTab = tab(failed.container, 'Output');
    expect(failedTab.querySelectorAll('[aria-hidden="true"]')).toHaveLength(1);
    expect(failedTab.textContent).toContain('✗');
    expect(failedTab.querySelector('.sr-only')!.textContent).toContain('(failed)');
    expect(failedTab.textContent).not.toContain('cancelled');
    expect(banners(failed.container)).toHaveLength(0);
    cleanup();

    vi.restoreAllMocks();
    withNodeRef('node_m', {
      getSnapshot: () => ({
        value: 'completed', context: { runId: '41' }, children: {},
        matches: (state: unknown) => state === 'completed',
      }),
    });
    const completed = render(InspectorPanel);
    await waitFor(() => expect(tab(completed.container, 'Output')).toBeDefined());
    expect(tab(completed.container, 'Output').textContent).toBe('Output');
    expect(banners(completed.container)).toHaveLength(0);
    expect(completed.queryByTestId('node-error-box')).toBeNull();
  });

  it('a reason the canvas does not know reads "Cancelled: <reason>", none reads "Cancelled"', async () => {
    const unknown = await bannerAfter({ type: 'CANCELLED', cancelReason: 'quota_exceeded' });
    expect(words(unknown.banner)).toBe('Cancelled: quota_exceeded');
    cleanup();
    const none = await bannerAfter({ type: 'CANCELLED' });
    expect(words(none.banner)).toBe('Cancelled');
  });

  it('an upstream failure names the failed step above the tabs, then links its run into History', async () => {
    nodes.set([methodNode('node_m'), { ...methodNode('node_up'), data: { ...methodNode('node_up').data, label: 'Filter' } }]);
    tabRequest.set(null);
    selectRun(null);
    const { view, banner } = await bannerAfter(
      { type: 'UPSTREAM_FAILED', upstreamNodeId: 'node_up', upstreamRunId: '40' });
    expect(words(banner)).toBe(`${said('upstream_failed')}: Filter r_40`);
    expect(tab(view.container, 'Config').classList.contains('active')).toBe(true);
    expect(aboveTabs(view.container, banner)).toBe(true);

    await fireEvent.click(within(banner).getByRole('button', { name: 'r_40' }));
    expect(get(tabRequest)).toBe('history');
    expect(get(selectedRunId)).toBe('40');
    tabRequest.set(null);
    selectRun(null);
  });

  it('an upstream step no longer on the canvas is named by its id', async () => {
    const { banner } = await bannerAfter(
      { type: 'UPSTREAM_FAILED', upstreamNodeId: 'node_gone', upstreamRunId: '40' });
    expect(words(banner)).toBe('Upstream step failed: node_gone r_40');
  });

  // The status row is the poller's, turned into the node's event by the
  // same mapping the poller uses.
  it.each<[string, { upstream_node_id?: string; upstream_run_id?: string; cancelled_due_to_run_id?: string }, string]>([
    ['the upstream node id', { upstream_run_id: '12', cancelled_due_to_run_id: '12' }, 'Upstream step failed'],
    ['the upstream run id', { upstream_node_id: 'node_up' }, 'Upstream step failed: Filter'],
    ['both upstream ids', {}, 'Upstream step failed'],
  ])('a status row lacking %s shows what is known, with no placeholder and no run link', async (_lacking, ids, text) => {
    nodes.set([methodNode('node_m'), { ...methodNode('node_up'), data: { ...methodNode('node_up').data, label: 'Filter' } }]);
    const event = runStatusToNodeState(
      { ...NO_REMOTE_PUSH, status: 'cancelled', cancel_reason: 'upstream_failed', ...ids });
    const { banner } = await bannerAfter(event as NodeRunEvent);
    expect(words(banner)).toBe(text);
    expect(within(banner).queryByRole('button')).toBeNull();
  });
});
