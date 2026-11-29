/**
 * What a load does with a link's two ends.
 *
 * A nameless link (one that names no input) is drawn at its target method's only declared
 * input and saved with that name. Into a method that declares several inputs,
 * or none, it is left off the canvas: no edge, a notice naming it, and no
 * link in a save. A link that gives one end two different names is left off
 * the same way. A save names both ends by their slot keys.
 *
 * The shared corpus (`graph/__tests__/graph.corpus.test.ts`) holds the rule
 * against the server's, one case per method contract. Here: what follows on
 * the canvas (the edge, the notice, the save, the Inspector), and the targets
 * the corpus has no case for (a pinned version, a draft, a system node).
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { get } from 'svelte/store';
import {
  nodes, edges, modules, pipelineName, resetNodeCounter, flashToast, dismissFlash, showFlash,
} from '../stores';
import { loadPipeline, exportPipeline } from '../pipeline';
import { compilePipelineToJSON } from '../compile';
import { isDuplicateSlotEdge } from '../../graph/legality';
import { optionsLookupPlan } from '../../inspector/nodeEdits';
import type { MethodDef, PipelineJSON, PipelineNode, SlotDef } from '../../shared/types';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';

// This file's directory: vite-node injects `__dirname`; fall back to the
// module URL where it does not.
const HERE = typeof __dirname === 'string'
  ? __dirname
  : fileURLToPath(new URL('.', import.meta.url));

const slots = (...names: string[]): SlotDef[] => names.map(name => ({ name, type: 'csv' }));

function method(name: string, inputs: string[], extra: Partial<MethodDef> = {}): MethodDef {
  return { name, module: 'mod', inputs: slots(...inputs), outputs: slots('out'), params: [], ...extra };
}

const SELECTOR: PipelineNode = {
  id: 'node_1', type: 'input_selector', method: '', module: '', params: {}, samples: ['s1'],
};

function methodNode(id: string, name: string, extra: Partial<PipelineNode> = {}): PipelineNode {
  return { id, type: 'method', method: name, module: 'mod', params: {}, ...extra };
}

/** A selector feeding `target` through one nameless link. */
function docInto(target: PipelineNode, link: Record<string, unknown> = {}): PipelineJSON {
  return {
    name: 'p',
    samples: ['s1'],
    nodes: [SELECTOR, target],
    links: [{ source: 'node_1', target: target.id, sourceHandle: 'output', ...link }],
  } as unknown as PipelineJSON;
}

/** The input the one loaded edge into `nodeId` is drawn at. */
function drawnAt(nodeId: string): string | null | undefined {
  return get(edges).find(e => e.target === nodeId)?.targetHandle;
}

/** A saved link, without the keys a save leaves unset. */
const savedLinks = () => exportPipeline().links.map(l => JSON.parse(JSON.stringify(l)));

beforeEach(() => {
  nodes.set([]);
  edges.set([]);
  dismissFlash();
  pipelineName.set('p');
  resetNodeCounter(0);
  modules.set([{
    name: 'mod',
    methods: [
      method('measure', ['table']),
      method('annotate', ['reference', 'data']),
      method('report', []),
      { ...method('split', ['data']), outputs: slots('left', 'right') },
    ],
  }]);
});

describe('a loaded nameless link, into a method that declares one input', () => {
  it('is drawn at that input, whatever the input is called, with no notice', async () => {
    const loaded = await loadPipeline(docInto(methodNode('node_2', 'measure')));
    expect(drawnAt('node_2')).toBe('table');
    expect(loaded.leftOut).toEqual([]);
    expect(get(flashToast)).toBeNull();
  });

  it('is saved naming that input', async () => {
    await loadPipeline(docInto(methodNode('node_2', 'measure')));
    expect(savedLinks()).toEqual([
      { source: 'node_1', target: 'node_2', source_slot: 'output', target_slot: 'table' },
    ]);
  });

  it('occupies its input: a second link into it is refused', async () => {
    await loadPipeline(docInto(methodNode('node_2', 'measure')));
    expect(isDuplicateSlotEdge(
      { source: 'node_9', target: 'node_2', targetHandle: 'table' }, get(edges), () => false,
    )).toBe(true);
  });

  it('is the upstream the Inspector lists for a parameter that takes its options from that input', async () => {
    modules.set([{
      name: 'mod',
      methods: [method('measure', ['table'], {
        params: [{ name: 'column', type: 'str', options_from: 'table' }],
      })],
    }]);
    await loadPipeline(docInto(methodNode('node_2', 'measure')));

    const node = get(nodes).find(n => n.id === 'node_2')!;
    const compiled = compilePipelineToJSON({
      name: 'p', nodes: get(nodes), edges: get(edges), samples: ['s1'],
    });
    const plan = optionsLookupPlan(node, node.data, get(edges), get(nodes), compiled);
    expect(plan.column.upstreams.map(u => [u.input, u.nodeId])).toEqual([['table', 'node_1']]);
  });

  it('into a pinned node is read by the pinned version\'s inputs, not the newest\'s', async () => {
    const pinned = {
      label: 1, identity: 'id-v1', newest: false,
      inputs: slots('table'), outputs: slots('out'), params: [],
    };
    const newest = {
      label: 2, identity: 'id-v2', newest: true,
      inputs: slots('lookup', 'data'), outputs: slots('out'), params: [],
    };
    modules.set([{
      name: 'mod',
      methods: [method('annotate', ['lookup', 'data'], { versions: [pinned, newest] })],
    }]);

    await loadPipeline(docInto(methodNode('node_2', 'annotate', { version: 'id-v1' })));
    expect(drawnAt('node_2')).toBe('table');

    const loaded = await loadPipeline(docInto(methodNode('node_2', 'annotate')));
    expect(get(edges)).toEqual([]);
    expect(loaded.leftOut.map(l => l.why)).toEqual(['several-inputs']);
  });

  it('into a draft node is read by the draft\'s inputs', async () => {
    const draft = {
      module: 'mod', method: 'annotate', kind: 'version' as const, folder: 'drafts/annotate',
      valid: true, reasons: [],
      inputs: slots('cells'), outputs: slots('out'), params: [],
    };
    modules.set([{
      name: 'mod',
      methods: [method('annotate', ['reference', 'data'], { draft })],
    }]);
    await loadPipeline(docInto(methodNode('node_2', 'annotate', { version: 'draft', folder: 'drafts/annotate' })));
    expect(drawnAt('node_2')).toBe('cells');
  });
});

describe('a loaded nameless link, into a method that declares several inputs', () => {
  it('is not drawn, is named in the notice, and is not saved', async () => {
    const loaded = await loadPipeline(docInto(methodNode('node_2', 'annotate')));

    expect(get(edges)).toEqual([]);
    expect(loaded.leftOut).toHaveLength(1);
    expect(get(flashToast)).toMatchObject({
      kind: 'error',
      message: 'Left out 1 link that does not name the input it feeds: '
        + 'Input Selector to annotate (mod.annotate\'s inputs: reference, data). '
        + 'Connect it to the input it should feed.',
    });
    expect(exportPipeline().links).toEqual([]);
    // Both nodes are on the canvas, for the user to connect.
    expect(get(nodes).map(n => n.id)).toEqual(['node_1', 'node_2']);
  });

  it('leaves the method\'s inputs free: a link drawn into either is accepted', async () => {
    await loadPipeline(docInto(methodNode('node_2', 'annotate')));
    for (const targetHandle of ['reference', 'data']) {
      expect(isDuplicateSlotEdge(
        { source: 'node_1', target: 'node_2', targetHandle }, get(edges), () => false,
      )).toBe(false);
    }
  });

  it('keeps its notice when the caller shows its own flash as the load returns', async () => {
    const settled = loadPipeline(docInto(methodNode('node_2', 'annotate')));
    showFlash('Loaded p into canvas', 'success');
    await settled;
    expect(get(flashToast)?.message).toMatch(/^Left out 1 link/);
  });

  it('is counted and listed with every other link left out', async () => {
    const loaded = await loadPipeline({
      name: 'p',
      samples: ['s1'],
      nodes: [
        SELECTOR,
        methodNode('node_2', 'measure'),
        methodNode('node_3', 'annotate'),
        methodNode('node_4', 'report'),
      ],
      links: [
        { source: 'node_1', target: 'node_2' },
        { source: 'node_2', target: 'node_3', source_slot: 'out' },
        { source: 'node_2', target: 'node_4', source_slot: 'out' },
      ],
    } as unknown as PipelineJSON);

    expect(get(edges).map(e => [e.source, e.target])).toEqual([['node_1', 'node_2']]);
    expect(loaded.leftOut.map(l => l.link.target)).toEqual(['node_3', 'node_4']);
    expect(get(flashToast)?.message).toBe(
      'Left out 2 links that do not name the input they feed: '
      + 'measure to annotate (mod.annotate\'s inputs: reference, data); '
      + 'measure to report (mod.report declares no inputs). '
      + 'Connect each to the input it should feed.',
    );
  });
});

describe('a loaded nameless link, into a method that declares no inputs', () => {
  it('is not drawn, is named in the notice, and is not saved', async () => {
    await loadPipeline(docInto(methodNode('node_2', 'report')));

    expect(get(edges)).toEqual([]);
    expect(get(flashToast)).toMatchObject({
      kind: 'error',
      message: 'Left out 1 link that does not name the input it feeds: '
        + 'Input Selector to report (mod.report declares no inputs).',
    });
    expect(exportPipeline().links).toEqual([]);
  });
});

describe('a loaded nameless link, into a node the rule does not read', () => {
  it('into a method the canvas cannot find is kept, without a name, through a save', async () => {
    const loaded = await loadPipeline(docInto(methodNode('node_2', 'gone')));
    expect(drawnAt('node_2')).toBeNull();
    expect(loaded.leftOut).toEqual([]);
    expect(get(flashToast)).toBeNull();
    expect(savedLinks()).toEqual([{ source: 'node_1', target: 'node_2', source_slot: 'output' }]);
  });

  it('into a selector or a run reference is kept as the document has it', async () => {
    const targets: PipelineNode[] = [
      { id: 'node_2', type: 'input_selector', method: '', module: '', params: {}, samples: [] },
      { id: 'node_2', type: 'run_reference', method: '', module: '', params: {}, run_id: 'r_1' },
    ];
    for (const target of targets) {
      const loaded = await loadPipeline(docInto(target));
      expect(drawnAt('node_2'), target.type).toBeNull();
      expect(loaded.leftOut, target.type).toEqual([]);
      expect(savedLinks(), target.type).toEqual([
        { source: 'node_1', target: 'node_2', source_slot: 'output' },
      ]);
    }
  });
});

describe('a loaded link that names its ends', () => {
  it('is drawn at the input it names, in either spelling', async () => {
    await loadPipeline(docInto(methodNode('node_2', 'annotate'), { targetHandle: 'reference' }));
    expect(drawnAt('node_2')).toBe('reference');

    await loadPipeline(docInto(methodNode('node_2', 'annotate'), { target_slot: 'reference' }));
    expect(drawnAt('node_2')).toBe('reference');
  });

  it('written with handle keys is saved with slot keys and no handle key', async () => {
    await loadPipeline(docInto(methodNode('node_2', 'annotate'), { targetHandle: 'data' }));
    expect(savedLinks()).toEqual([
      { source: 'node_1', target: 'node_2', source_slot: 'output', target_slot: 'data' },
    ]);
  });

  it('in the shipped demo pipeline is drawn between the slots the file names, and saved as the file has it', async () => {
    const demo: PipelineJSON = JSON.parse(readFileSync(
      resolve(HERE, '../../../../../../demo/assets/pipeline.json'), 'utf-8',
    ));
    expect(demo.links.length).toBeGreaterThan(0);

    const loaded = await loadPipeline(demo);

    expect(loaded.leftOut).toEqual([]);
    expect(get(edges).map(e => ({
      source: e.source, target: e.target, source_slot: e.sourceHandle, target_slot: e.targetHandle,
    }))).toEqual(demo.links);
    expect(savedLinks()).toEqual(demo.links);
  });

  it('leaves from the output its source_slot names', async () => {
    await loadPipeline({
      name: 'p',
      samples: ['s1'],
      nodes: [SELECTOR, methodNode('node_2', 'split'), methodNode('node_3', 'measure')],
      links: [
        { source: 'node_1', target: 'node_2', target_slot: 'data' },
        { source: 'node_2', target: 'node_3', source_slot: 'right', target_slot: 'table' },
      ],
    } as unknown as PipelineJSON);
    expect(get(edges).find(e => e.target === 'node_3')?.sourceHandle).toBe('right');
  });

  it('twice and differently is not drawn, is named in the notice, and is not saved', async () => {
    await loadPipeline(docInto(
      methodNode('node_2', 'annotate'), { target_slot: 'data', targetHandle: 'reference' },
    ));
    expect(get(edges)).toEqual([]);
    expect(get(flashToast)?.message).toBe(
      'Left out 1 link that names its input twice and differently: '
      + 'Input Selector to annotate (\'data\' and \'reference\'). '
      + 'Connect it to the input it should feed.',
    );
    expect(exportPipeline().links).toEqual([]);

    await loadPipeline({
      name: 'p',
      samples: ['s1'],
      nodes: [SELECTOR, methodNode('node_2', 'split'), methodNode('node_3', 'measure')],
      links: [
        { source: 'node_1', target: 'node_2', target_slot: 'data' },
        { source: 'node_2', target: 'node_3', source_slot: 'right', sourceHandle: 'left', target_slot: 'table' },
      ],
    } as unknown as PipelineJSON);
    expect(get(edges).map(e => e.target)).toEqual(['node_2']);
    expect(get(flashToast)?.message).toBe(
      'Left out 1 link that names its output twice and differently: '
      + 'split to measure (\'right\' and \'left\'). '
      + 'Connect it from the output it should leave.',
    );
  });
});
