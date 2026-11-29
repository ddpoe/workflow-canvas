/**
 * A value typed into a parameter row and not locked is still there, still
 * unlocked, when the user selects another node and comes back.
 *
 * Driven the way a user drives it: the Inspector is rendered on a selected
 * node, the value is typed into the row's box, and the selection moves to
 * another node and back. Nothing is locked on the way, so the node's saved
 * value does not change.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, fireEvent, cleanup, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import InspectorPanel from '../InspectorPanel.svelte';
import { clearKeptDrafts } from '../rowActors';
import { nodes, edges, selectedNodeId, modules, samples } from '../../builder/stores';
import type { Node } from '@xyflow/svelte';
import type { CanvasNodeData, ModuleDef } from '../../shared/types';

const CONTRACT: ModuleDef = {
  name: 'mod_a',
  methods: [{
    name: 'm_a', module: 'mod_a',
    inputs: [{ name: 'data', type: 'csv' }],
    outputs: [{ name: 'output', type: 'csv' }],
    params: [{ name: 'alpha', type: 'int', contractType: 'int', required: false, default: 1 }],
  }],
};

function methodNode(id: string, alpha: number): Node<CanvasNodeData> {
  return {
    id, type: 'custom', position: { x: 0, y: 0 },
    data: {
      label: id, method: 'm_a', module: 'mod_a',
      inputs: CONTRACT.methods[0].inputs, outputs: CONTRACT.methods[0].outputs,
      params: CONTRACT.methods[0].params, paramValues: { alpha },
      runStatus: 'idle', expanded: false, nodeType: 'method',
    } as CanvasNodeData,
  };
}

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, json: async () => null })));
  clearKeptDrafts();
  nodes.set([methodNode('node_a', 5), methodNode('node_b', 2)]);
  edges.set([]);
  samples.set([]);
  modules.set([CONTRACT]);
  selectedNodeId.set('node_a');
});

afterEach(() => {
  cleanup();
  clearKeptDrafts();
  selectedNodeId.set(null);
  nodes.set([]);
  modules.set([]);
  vi.unstubAllGlobals();
});

/** The `alpha` row of the node the Inspector shows. */
function alphaRow(container: HTMLElement): HTMLElement | null {
  return container.querySelector('.param-block[data-param="alpha"] .row');
}

function alphaBox(container: HTMLElement): HTMLInputElement | null {
  return container.querySelector('.param-block[data-param="alpha"] .row input.text');
}

describe('an unlocked edit in the Inspector', () => {
  it('is still there, and still unlocked, after selecting another node and coming back', async () => {
    const { container } = render(InspectorPanel);
    await waitFor(() => expect(alphaBox(container)?.value).toBe('5'));

    // Type over the saved value and leave the row unlocked.
    await fireEvent.input(alphaBox(container)!, { target: { value: '7' } });
    expect(alphaRow(container)!.classList.contains('editing')).toBe(true);

    // Select the other node: the Inspector shows its row.
    selectedNodeId.set('node_b');
    await waitFor(() => expect(alphaBox(container)?.value).toBe('2'));

    // Select the first node again.
    selectedNodeId.set('node_a');
    await waitFor(() => expect(alphaBox(container)?.value).toBe('7'));
    expect(alphaBox(container)!.readOnly).toBe(false);
    expect(alphaRow(container)!.classList.contains('editing')).toBe(true);
    expect(alphaRow(container)!.querySelector('.gutter')!.getAttribute('title')).toBe('unlocked');

    // Nothing was locked on the way: the node's saved value is unchanged.
    expect(get(nodes).find(n => n.id === 'node_a')!.data.paramValues.alpha).toBe(5);
  });
});
