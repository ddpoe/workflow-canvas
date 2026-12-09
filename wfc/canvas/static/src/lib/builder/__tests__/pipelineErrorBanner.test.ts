/**
 * The pipeline-error banner over the canvas.
 *
 * `PipelineErrorBanner.svelte` renders what `setPipelineError` holds: a
 * header line, the items under it as a bulleted list (styled like the
 * Inspector's "✗ The server refused this step" box), the hint, and the ×
 * that dismisses it. A caller with one message passes no items and gets
 * that message alone. The callers that pass items: Validate refused
 * (`Toolbar.svelte`, one item per error the server returned) and the
 * required-params check before Run (`lockFlow.ts::startRun`, one item per
 * param), which this file drives through the Validate button and the store.
 * A Validate line carries the node it names: it leads with that node's
 * label, and a click on the label selects the node.
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import { get } from 'svelte/store';
import { render, cleanup, fireEvent } from '@testing-library/svelte';
import PipelineErrorBanner from '../PipelineErrorBanner.svelte';
import Toolbar from '../Toolbar.svelte';
import { methodNode } from '../nodeData';
import { nodes, edges, runState, selectedNodeId } from '../stores';
import { centerOnNodeRequest } from '../../shared/uiState';
import { refusalHighlight } from '../nodeRefusals';
import type { MethodDef, PipelineError } from '../../shared/types';

afterEach(() => { cleanup(); nodes.set([]); edges.set([]); vi.restoreAllMocks(); });

/** A method with no slots; a node of it is labelled `qc`. */
const QC = { name: 'qc', module: 'mod_a', inputs: [], outputs: [], params: [],
  versions: [{ label: 1, identity: 'id-1', newest: true, inputs: [], outputs: [], params: [] }] } as unknown as MethodDef;

function mount(error: PipelineError, onDismiss = () => {}): HTMLElement {
  const { container } = render(PipelineErrorBanner, { props: { error, onDismiss } });
  return container.querySelector('[data-testid="pipeline-error-banner"]') as HTMLElement;
}

describe('the banner renders a header and its items as a list', () => {
  it('a header with items renders one list item per item under the header, then the hint', () => {
    const banner = mount({
      kind: 'not_found',
      message: 'Validation errors:',
      items: ["Node 'n1': parameter 'x' is not declared", 'Pipeline has no samples'],
      hint: "Fix each issue in the pipeline, or in the method's files if it says so, then click Validate again.",
    });
    expect(banner.querySelector('.pe-head')!.textContent).toBe('Validation errors:');
    expect([...banner.querySelectorAll('li')].map(li => li.textContent))
      .toEqual(["Node 'n1': parameter 'x' is not declared", 'Pipeline has no samples']);
    expect(banner.querySelector('.pe-node')).toBeNull();
    expect(banner.querySelector('.pe-hint')!.textContent).toBe("Fix each issue in the pipeline, or in the method's files if it says so, then click Validate again.");
    // The refused box's ✗ glyph.
    expect(banner.querySelector('.pe-icon')!.textContent!.trim()).toBe('✗');
  });

  it('a single message renders alone, with no list', () => {
    const banner = mount({ kind: 'unknown', message: 'Validation request failed: offline' });
    expect(banner.querySelector('.pe-message')!.textContent).toBe('Validation request failed: offline');
    expect(banner.querySelector('ul')).toBeNull();
    expect(banner.querySelector('.pe-hint')).toBeNull();
  });

  it('a readiness kind keeps its own icon', () => {
    expect(mount({ kind: 'not_runnable_docker', message: 'Docker is not running' })
      .querySelector('.pe-icon')!.textContent!.trim()).toBe('🐳');
  });

  it('the × dismisses it', async () => {
    const onDismiss = vi.fn();
    const banner = mount({ message: 'x' }, onDismiss);
    await fireEvent.click(banner.querySelector('.pe-close')!);
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});

describe('Validate refused sets a header and one item per error the server returned', () => {
  afterEach(() => { vi.unstubAllGlobals(); runState.set({ jobId: null, running: false, pipelineError: null }); });

  it('each line appears once, a draft refusal included, led by the label of the node it names', async () => {
    const unwired = "Node 'n1': demo.label declares input 'mask', which nothing is connected to.";
    const draft = "Node 'n2' (demo.plot): its draft has no selected script";
    const whole = 'Pipeline has no samples';
    const renamed = methodNode('n2', { x: 0, y: 200 }, QC, {});
    nodes.set([methodNode('n1', { x: 0, y: 0 }, QC, {}), { ...renamed, data: { ...renamed.data, label: 'Plot cells' } }]);
    // The validate route's shape: `errors` holds the words, `refusals` the
    // same refusals each with its node; a draft refusal is in both.
    // Each refusal also carries its words after the node's label as parts.
    const unwiredWords = "input 'mask' is declared, and nothing is connected to it.";
    const draftWords = 'its draft has no selected script';
    const verdict = { valid: false, errors: [unwired, draft, whole], warnings: [],
      refusals: [
        { nodeId: 'n1', message: unwired, messageParts: [{ text: unwiredWords, nodeId: null }] },
        { nodeId: 'n2', message: draft, messageParts: [{ text: draftWords, nodeId: null }] },
        { nodeId: null, message: whole, messageParts: [{ text: whole, nodeId: null }] },
      ],
      draftRefusals: [{ nodeId: 'n2', message: draft, messageParts: [{ text: draftWords, nodeId: null }] }] };
    vi.stubGlobal('fetch', vi.fn(async (url: string) => (url.includes('/api/workflow/validate')
      ? new Response(JSON.stringify(verdict))
      : new Response('{}', { status: 404 }))));
    const { getByText } = render(Toolbar);
    await fireEvent.click(getByText('Validate'));
    await vi.waitFor(() => expect(get(runState).pipelineError).not.toBeNull());
    const banner = mount(get(runState).pipelineError!);
    expect(banner.querySelector('.pe-head')!.textContent).toBe('Validation errors:');
    // The words follow the label: no node id, no "Node '<id>'" opening.
    expect([...banner.querySelectorAll('.pe-text')].map(s => s.textContent)).toEqual([unwiredWords, draftWords, whole]);
    expect(banner.textContent).not.toContain("'n1'");
    expect(banner.textContent).not.toContain("'n2'");
    // Each line naming a node leads with that node's label; the whole-document
    // line has none.
    expect([...banner.querySelectorAll('li')].map(li => li.querySelector('.pe-node')?.textContent ?? null))
      .toEqual(['qc', 'Plot cells', null]);
  });
});

/** A link refusal as the validate route sends it: `n1`'s input comes from `n2`. */
const LINK_REFUSAL = {
  nodeId: 'n1', otherNodeId: 'n2',
  message: "Node 'n1': a link into input 'data' comes from 'n2', whose method declares no output 'table'",
  messageParts: [
    { text: "a link into input 'data' comes from ", nodeId: null },
    { text: null, nodeId: 'n2' },
    { text: ", whose method declares no output 'table'", nodeId: null },
  ],
};

describe('a link refusal names its other end by label, and hovering a line highlights its nodes', () => {
  it('the other end is its label on a button that selects it', async () => {
    const other = methodNode('n2', { x: 0, y: 200 }, QC, {});
    nodes.set([methodNode('n1', { x: 0, y: 0 }, QC, {}), { ...other, data: { ...other.data, label: 'Plot cells' } }]);
    const banner = mount({ message: 'Validation errors:', items: [LINK_REFUSAL] });
    expect(banner.querySelector('li')!.textContent)
      .toBe("qc a link into input 'data' comes from Plot cells, whose method declares no output 'table'");
    const mention = banner.querySelector('.pe-text button') as HTMLElement;
    expect(mention.getAttribute('data-node-id')).toBe('n2');
    await fireEvent.click(mention);
    expect(get(selectedNodeId)).toBe('n2');
    centerOnNodeRequest.set(null);
  });

  it('the pointer on a line highlights its node and a link\'s other end; leaving clears it', async () => {
    nodes.set([methodNode('n1', { x: 0, y: 0 }, QC, {}), methodNode('n2', { x: 0, y: 200 }, QC, {}),
      methodNode('n3', { x: 0, y: 400 }, QC, {})]);
    const banner = mount({ message: 'Validation errors:', items: [
      LINK_REFUSAL, { nodeId: 'n3', message: "Node 'n3': x", messageParts: [{ text: 'x', nodeId: null }] },
    ] });
    const [link, plain] = [...banner.querySelectorAll('li')];
    await fireEvent.mouseEnter(link);
    expect([...get(refusalHighlight)].sort()).toEqual(['n1', 'n2']);
    await fireEvent.mouseLeave(link);
    expect(get(refusalHighlight).size).toBe(0);
    await fireEvent.mouseEnter(plain);
    expect([...get(refusalHighlight)]).toEqual(['n3']);
    await fireEvent.mouseLeave(plain);
    expect(get(refusalHighlight).size).toBe(0);
  });
});

describe('a banner line naming a node selects that node', () => {
  it('a click on the label selects only that node and asks the canvas to centre it', async () => {
    nodes.set([
      { ...methodNode('n1', { x: 0, y: 0 }, QC, {}), selected: true },
      methodNode('n2', { x: 0, y: 200 }, QC, {}),
    ]);
    selectedNodeId.set('n1');
    const banner = mount({ kind: 'not_found', message: 'Validation errors:',
      items: [{ nodeId: 'n2', message: "Node 'n2': parameter 'x' is not declared" }] });
    await fireEvent.click(banner.querySelector('.pe-node')!);
    expect(get(nodes).map(n => [n.id, n.selected ?? false])).toEqual([['n1', false], ['n2', true]]);
    expect(get(selectedNodeId)).toBe('n2');
    expect(get(centerOnNodeRequest)).toBe('n2');
    centerOnNodeRequest.set(null);
  });

  it('a line whose node has left the canvas shows its id and selects nothing', async () => {
    nodes.set([methodNode('n1', { x: 0, y: 0 }, QC, {})]);
    selectedNodeId.set(null);
    const banner = mount({ message: 'Validation errors:', items: [{ nodeId: 'gone', message: "Node 'gone': x" }] });
    expect(banner.querySelector('.pe-node')!.textContent).toBe('gone');
    await fireEvent.click(banner.querySelector('.pe-node')!);
    expect(get(selectedNodeId)).toBeNull();
  });
});

describe('the required-params check before Run sets a header and one item per param', () => {
  it('each missing required param is its own item, with no bullet typed into the text', async () => {
    const root = await import('../../machines/root');
    const dispatched = vi.spyOn(root, 'dispatchRun').mockImplementation(() => {});
    const slots = { inputs: [], outputs: [], params: [
      { name: 'alpha', type: 'str', required: true },
      { name: 'beta', type: 'str', required: true },
    ] };
    const def = { name: 'qc', module: 'mod_a', ...slots,
      versions: [{ label: 1, identity: 'id-1', newest: true, ...slots }] } as unknown as MethodDef;
    nodes.set([methodNode('n1', { x: 0, y: 0 }, def, {})]);
    const { startRun } = await import('../lockFlow');
    await startRun();
    expect(get(runState).pipelineError).toEqual({
      kind: 'not_found',
      message: 'Cannot run — required params missing:',
      items: ['qc.alpha is required', 'qc.beta is required'],
      hint: 'Fill in the listed params (or set a default) before running.',
    });
    expect(dispatched).not.toHaveBeenCalled();
  });
});
