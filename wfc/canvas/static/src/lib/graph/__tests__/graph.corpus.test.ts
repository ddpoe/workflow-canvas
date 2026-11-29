/**
 * The shared shape corpus, Vitest half (Graph unit, testing requirement
 * "Agreement: the shared shape corpus").
 *
 * Reads the same literal entries as `tests/test_graph_corpus.py` — the
 * corpus sits outside the Vite root, so it is read with `fs` relative to
 * this file — and calls the pure functions under `src/lib/graph/`. The
 * no-slot entries are loaded through `loadPipeline`, so what is compared is
 * the input the canvas draws the link at, or that it leaves the link off
 * where the package refuses it. The link-names entries are read by
 * `linkEndName` and then loaded and saved. An entry the client does not
 * answer is skipped visibly with its reason. Neither side derives its own
 * expectation.
 *
 * `CORPUS_MATRIX=1` runs the entries flagged `divergesUntilCommitB` instead
 * of skipping them — the executed agreement matrix.
 */
import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join, resolve } from 'node:path';
import { isDuplicateSlotEdge, type SlotLink } from '../legality';
import { collapsedNodeIds, collapsedBundledSamples, projectRuns } from '../projection';
import { get } from 'svelte/store';
import { nodes, edges, modules } from '../../builder/stores';
import { loadPipeline } from '../../builder/pipeline';
import { compilePipelineToJSON } from '../../builder/compile';
import { linkEndName, type DocumentLink } from '../linkInput';
import type { ModuleDef } from '../../shared/types';

// This file's directory: vite-node injects `__dirname`; fall back to the
// module URL where it does not.
const HERE = typeof __dirname === 'string'
  ? __dirname
  : fileURLToPath(new URL('.', import.meta.url));
const CORPUS = resolve(HERE, '../../../../../../../tests/shapes/graph');

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Entry = any;

function entries(family: string): Entry[] {
  const dir = join(CORPUS, family);
  return readdirSync(dir)
    .filter(f => f.endsWith('.json'))
    .sort()
    .map(f => JSON.parse(readFileSync(join(dir, f), 'utf-8')));
}

const sameLink = (a: SlotLink, b: SlotLink) =>
  a.source === b.source && a.target === b.target
  && (a.targetHandle ?? null) === (b.targetHandle ?? null);

describe('shape corpus — legality (the connect-time predicate)', () => {
  for (const entry of entries('legality')) {
    const client = entry.client;
    if (!client.answers) {
      it.skip(`${entry.id} — client does not answer: ${client.reason}`, () => {});
      continue;
    }
    it(`${entry.id} → ${client.verdict}`, () => {
      const candidate: SlotLink = client.candidate;
      const existing: SlotLink[] = entry.document.links.filter(
        (l: SlotLink) => !sameLink(l, candidate),
      );
      const references = new Set<string>(
        entry.document.nodes
          .filter((n: { type?: string }) => n.type === 'run_reference')
          .map((n: { id: string }) => n.id),
      );
      const refused = isDuplicateSlotEdge(
        candidate, existing, id => !!id && references.has(id),
      );
      expect(refused ? 'refuse' : 'accept').toBe(client.verdict);
    });
  }
});

/**
 * A corpus contract map (the server's shape: `module.method` keys, slots as
 * records in declared order) as the palette modules the canvas holds.
 */
function modulesOf(contractMap: Record<string, Entry>): ModuleDef[] {
  const slots = (record: Record<string, { type?: string }> | undefined) =>
    Object.entries(record ?? {}).map(([name, slot]) => ({ name, type: slot.type ?? 'csv' }));
  const byModule = new Map<string, ModuleDef>();
  for (const [key, contract] of Object.entries(contractMap)) {
    const dot = key.indexOf('.');
    const moduleName = key.slice(0, dot);
    const mod = byModule.get(moduleName) ?? { name: moduleName, methods: [] };
    mod.methods.push({
      name: key.slice(dot + 1),
      module: moduleName,
      inputs: slots(contract.input_slots),
      outputs: slots(contract.output_slots),
      params: [],
    });
    byModule.set(moduleName, mod);
  }
  return [...byModule.values()];
}

describe('shape corpus — no-slot links (the input a loaded link is drawn at, or left off)', () => {
  for (const entry of entries('no-slot')) {
    const client = entry.client;
    if (!client.answers) {
      it.skip(`${entry.id} — client does not answer: ${client.reason}`, () => {});
      continue;
    }
    const answers = entry.expect.links
      .map((l: { input: string | null; refused?: string }) =>
        (l.refused ? 'refused' : l.input ?? 'no input'))
      .join(', ');
    it(`${entry.id} → ${answers}`, async () => {
      modules.set(modulesOf(entry.contract_map));
      const loaded = await loadPipeline(entry.document);

      const drawn = get(edges);
      const between = (l: { source: string; target: string }, want: Entry) =>
        l.source === want.source && l.target === want.target;
      expect(entry.expect.links.length).toBeGreaterThan(0);
      for (const want of entry.expect.links) {
        const pair = `${want.source} → ${want.target}`;
        const edge = drawn.find(e => between(e, want));
        const leftOut = loaded.leftOut.find(l => between(l.link, want));
        if (want.refused) {
          expect(edge, pair).toBeUndefined();
          // The package's refusal says which of the two reasons applies.
          expect(leftOut?.why, pair).toBe(
            want.refused.includes('declares no inputs') ? 'no-inputs' : 'several-inputs',
          );
        } else {
          expect(leftOut, pair).toBeUndefined();
          expect(edge, pair).toBeDefined();
          expect(edge?.targetHandle, pair).toBe(want.input);
        }
      }
      expect(loaded.leftOut.length).toBe(
        entry.expect.links.filter((l: { refused?: string }) => l.refused).length,
      );
    });
  }
});

describe('shape corpus — link names (the two spellings of a link\'s ends)', () => {
  for (const entry of entries('link-names')) {
    const client = entry.client;
    if (!client.answers) {
      it.skip(`${entry.id} — client does not answer: ${client.reason}`, () => {});
      continue;
    }
    const refuses = entry.expect.errors.length > 0;
    it(`${entry.id} → ${refuses ? 'refused' : 'read by slot'}`, async () => {
      // The reading itself: each link's two ends, named by slot.
      const links: DocumentLink[] = entry.document.links;
      const twice: DocumentLink[] = [];
      links.forEach((link, i) => {
        const output = linkEndName(link, 'output');
        const input = linkEndName(link, 'input');
        if (output.twice || input.twice) {
          twice.push(link);
          // The package leaves a contradicted link as written.
          expect(entry.expect.links[i]).toEqual(link);
          return;
        }
        const bySlot: DocumentLink = { source: link.source, target: link.target };
        if (output.name) bySlot.source_slot = output.name;
        if (input.name) bySlot.target_slot = input.name;
        expect(bySlot).toEqual(entry.expect.links[i]);
      });
      expect(twice.length > 0).toBe(refuses);

      // And through the canvas: a load leaves the refused link off, and a
      // save writes every other link as the package's conversion has it.
      modules.set(modulesOf(entry.contract_map));
      const loaded = await loadPipeline(entry.document);
      expect(loaded.leftOut.map(l => l.link)).toEqual(twice);
      const saved = compilePipelineToJSON({
        name: entry.document.name, nodes: get(nodes), edges: get(edges), samples: [],
      }).links.map(l => JSON.parse(JSON.stringify(l)));
      expect(saved).toEqual(
        entry.expect.links.filter((_: DocumentLink, i: number) => !twice.includes(links[i])),
      );
    });
  }
});

describe('shape corpus — projection (the runs preview)', () => {
  const matrixRun = process.env.CORPUS_MATRIX === '1';
  for (const entry of entries('projection')) {
    const client = entry.client;
    if (!client.answers) {
      it.skip(`${entry.id} — client does not answer: ${client.reason}`, () => {});
      continue;
    }
    if (client.divergesUntilCommitB && !matrixRun) {
      it.skip(`${entry.id} — preview diverges from the engine until commit B (agreement matrix)`, () => {});
      continue;
    }
    it(entry.id, () => {
      const doc = entry.document;
      expect([...collapsedNodeIds(doc)].sort()).toEqual([...entry.expect.collapsed].sort());
      expect(collapsedBundledSamples(doc)).toEqual(entry.expect.bundle);
      const rows = projectRuns(doc).map(r => ({
        node: r.nodeId, sample: r.sample, variant: r.variant, reused: r.reused,
      }));
      expect(rows).toEqual(entry.expect.rows);
    });
  }
});
