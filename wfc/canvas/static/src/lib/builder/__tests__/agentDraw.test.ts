/**
 * An agent's draw as the tab decides it (wfc-mcp catalog cases 20, 21, 27):
 * the stamp leaves positions out, a draw over a changed Builder warns unless
 * Always allow is set, and a draw keeps the Builder's positions for the
 * nodes it already has while a new node never lands on another.
 */
import { describe, it, expect } from 'vitest';
import {
  builderChanged, builderStamp, decideDraw, keepBuilderPositions, overwriteWarns, type DrawSettings,
} from '../agentDraw';
import { placeUnplaced, COLUMN_GAP, ROW_GAP } from '../layout';
import type { PipelineJSON } from '../../shared/types';

function doc(over: Partial<PipelineJSON> = {}): PipelineJSON {
  return {
    name: 'p',
    nodes: [
      { id: 'a', type: 'method', method: 'm', module: 'mod', params: { k: 1 }, position: { x: 0, y: 0 } },
      { id: 'b', type: 'method', method: 'm', module: 'mod', params: {}, position: { x: 320, y: 0 } },
    ],
    links: [{ source: 'a', target: 'b', source_slot: 'output', target_slot: 'data' }],
    samples: ['s1'],
    ...over,
  } as PipelineJSON;
}

describe('the Builder stamp', () => {
  it('is the same when only node positions differ, so moving nodes is no change', () => {
    const moved = doc();
    moved.nodes = moved.nodes.map(n => ({ ...n, position: { x: n.position!.x + 500, y: 90 } }));
    expect(builderStamp(moved)).toBe(builderStamp(doc()));
  });

  it('differs when a parameter, the name or a link differs', () => {
    const base = builderStamp(doc());
    const param = doc();
    param.nodes[0] = { ...param.nodes[0], params: { k: 2 } };
    expect(builderStamp(param)).not.toBe(base);
    expect(builderStamp(doc({ name: 'other' }))).not.toBe(base);
    expect(builderStamp(doc({ links: [] }))).not.toBe(base);
  });

  it('is short, so the agent sends back a few characters', () => {
    expect(builderStamp(doc()).length).toBeLessThan(40);
  });
});

describe('whether the user changed the Builder', () => {
  it('compares the draw stamp with the live one', () => {
    const live = builderStamp(doc());
    expect(builderChanged(live, live, false)).toBe(false);
    expect(builderChanged(builderStamp(doc({ name: 'before' })), live, false)).toBe(true);
  });

  it('treats a draw with no stamp as a change only over a Builder with nodes', () => {
    expect(builderChanged(null, 'x', true)).toBe(false);
    expect(builderChanged(null, 'x', false)).toBe(true);
  });
});

describe('the overwrite warning', () => {
  it('warns over a changed Builder unless Always allow is set', () => {
    expect(overwriteWarns(true, false)).toBe(true);
    expect(overwriteWarns(true, true)).toBe(false);
  });

  it('never warns over an unchanged Builder', () => {
    expect(overwriteWarns(false, false)).toBe(false);
    expect(overwriteWarns(false, true)).toBe(false);
  });
});

describe('loading a draw or asking', () => {
  const s = (load: boolean, allow: boolean): DrawSettings =>
    ({ load_without_asking: load, always_allow: allow, tidy_after_draw: true });

  it('asks with the bar unless Load without asking is set', () => {
    expect(decideDraw(false, s(false, false), false)).toEqual({ kind: 'ask' });
    expect(decideDraw(false, s(true, false), false)).toEqual({ kind: 'load', outcome: 'loaded_without_asking' });
  });

  it('asks over a changed Builder, unless Always allow lets the agent overwrite', () => {
    expect(decideDraw(true, s(false, false), false)).toEqual({ kind: 'ask' });
    expect(decideDraw(true, s(true, false), false)).toEqual({ kind: 'ask' });
    expect(decideDraw(true, s(true, true), false)).toEqual({ kind: 'load', outcome: 'overwrote_always_allow' });
    expect(decideDraw(true, s(false, true), false)).toEqual({ kind: 'ask' });
  });

  it('asks when the settings could not be read, or the draw was sent before', () => {
    expect(decideDraw(true, null, false)).toEqual({ kind: 'ask' });
    expect(decideDraw(false, s(true, true), true)).toEqual({ kind: 'ask' });
  });
});

describe('positions of a drawn pipeline', () => {
  it('keeps the Builder position of every node it has; the agent places only new nodes', () => {
    const drawn: PipelineJSON = {
      name: 'drawn',
      nodes: [
        { id: 'a', type: 'method', method: 'm', params: {}, position: { x: 999, y: 999 } },
        { id: 'c', type: 'method', method: 'm', params: {}, position: { x: 700, y: 50 } },
        { id: 'd', type: 'method', method: 'm', params: {} },
      ],
      links: [{ source: 'a', target: 'd' }],
      samples: [],
    } as PipelineJSON;
    const builder = new Map([['a', { x: 40, y: 40 }], ['b', { x: 360, y: 40 }]]);

    const merged = keepBuilderPositions(drawn, builder);

    expect(merged.nodes.find(n => n.id === 'a')!.position).toEqual({ x: 40, y: 40 });
    expect(merged.nodes.find(n => n.id === 'c')!.position).toEqual({ x: 700, y: 50 });
    expect(merged.nodes.find(n => n.id === 'd')!.position).toBeUndefined();
    // The drawn document itself is not changed.
    expect(drawn.nodes[0].position).toEqual({ x: 999, y: 999 });

    // The load then puts the unplaced node beside its feeder, on no other node.
    const placed = placeUnplaced(merged.nodes, merged.links);
    const d = placed.d;
    expect(d.x).toBe(40 + COLUMN_GAP);
    const taken = [{ x: 40, y: 40 }, { x: 700, y: 50 }];
    for (const t of taken) {
      expect(Math.abs(t.x - d.x) < COLUMN_GAP && Math.abs(t.y - d.y) < ROW_GAP).toBe(false);
    }
  });
});
