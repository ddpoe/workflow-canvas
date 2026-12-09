/**
 * Where a node goes on the canvas.
 *
 * Tidy lays every node out left to right in pipeline order: each node one
 * column right of its deepest parent, the nodes of a column stacked. A load
 * keeps every placed node where it was put and puts a node with no position
 * beside its feeder, never on top of another node.
 */
import { describe, it, expect } from 'vitest';
import { layoutByDepth, placeUnplaced, COLUMN_GAP, ROW_GAP } from '../layout';

const link = (source: string, target: string) => ({ source, target });

describe('layoutByDepth', () => {
  it('places a chain one column per step, left to right', () => {
    const pos = layoutByDepth(
      [{ id: 'sel' }, { id: 'seg' }, { id: 'quant' }],
      [link('sel', 'seg'), link('seg', 'quant')],
    );
    expect(pos.seg.x - pos.sel.x).toBe(COLUMN_GAP);
    expect(pos.quant.x - pos.seg.x).toBe(COLUMN_GAP);
    expect(new Set([pos.sel.y, pos.seg.y, pos.quant.y]).size).toBe(1);
  });

  it('puts a node with two parents one column right of the deeper one', () => {
    // sel -> a -> b -> join, and sel -> join directly: join follows b.
    const pos = layoutByDepth(
      [{ id: 'sel' }, { id: 'a' }, { id: 'b' }, { id: 'join' }],
      [link('sel', 'a'), link('a', 'b'), link('b', 'join'), link('sel', 'join')],
    );
    expect(pos.join.x - pos.b.x).toBe(COLUMN_GAP);
  });

  it('stacks the nodes of one column without overlap', () => {
    const pos = layoutByDepth(
      [{ id: 'sel' }, { id: 'cyto' }, { id: 'tissue' }],
      [link('sel', 'cyto'), link('sel', 'tissue')],
    );
    expect(pos.cyto.x).toBe(pos.tissue.x);
    expect(Math.abs(pos.cyto.y - pos.tissue.y)).toBe(ROW_GAP);
  });

  it('leaves a positioned node alone and returns no position for it', () => {
    const pos = layoutByDepth(
      [{ id: 'sel', position: { x: 5, y: 7 } }, { id: 'seg' }],
      [link('sel', 'seg')],
    );
    expect(pos.sel).toBeUndefined();
    expect(pos.seg).toBeDefined();
  });

  it('puts a node nothing links in the first column', () => {
    const pos = layoutByDepth(
      [{ id: 'sel' }, { id: 'seg' }, { id: 'lonely' }],
      [link('sel', 'seg')],
    );
    expect(pos.lonely.x).toBe(pos.sel.x);
  });
});

type Pos = { x: number; y: number };

/** Two node positions overlap when they are closer than one column and one row. */
function overlap(a: Pos, b: Pos): boolean {
  return Math.abs(a.x - b.x) < COLUMN_GAP && Math.abs(a.y - b.y) < ROW_GAP;
}

/** Every pair of positions that overlaps, as `a/b` id pairs. */
function overlaps(all: Record<string, Pos>): string[] {
  const ids = Object.keys(all);
  const out: string[] = [];
  for (let i = 0; i < ids.length; i++) {
    for (let j = i + 1; j < ids.length; j++) {
      if (overlap(all[ids[i]], all[ids[j]])) out.push(`${ids[i]}/${ids[j]}`);
    }
  }
  return out;
}

// Catalog case 25: with Tidy off, a load over placed and unplaced nodes
// keeps every placed node where it is and puts no node on top of another.
describe('placeUnplaced (a load with Tidy off)', () => {
  it('keeps placed nodes where they are and returns no position for them', () => {
    const pos = placeUnplaced(
      [{ id: 'sel', position: { x: 5, y: 7 } }, { id: 'seg', position: { x: 900, y: 400 } }, { id: 'new' }],
      [link('sel', 'seg'), link('seg', 'new')],
    );
    expect(pos.sel).toBeUndefined();
    expect(pos.seg).toBeUndefined();
    expect(Object.keys(pos)).toEqual(['new']);
  });

  it('puts an unplaced node beside its feeder, one column to the right', () => {
    const pos = placeUnplaced(
      [{ id: 'sel', position: { x: 5, y: 7 } }, { id: 'seg' }],
      [link('sel', 'seg')],
    );
    expect(pos.seg).toEqual({ x: 5 + COLUMN_GAP, y: 7 });
  });

  it('steps down one row at a time until the spot beside the feeder is free', () => {
    // Two placed nodes sit in the first two rows beside the feeder.
    const pos = placeUnplaced(
      [
        { id: 'sel', position: { x: 0, y: 0 } },
        { id: 'a', position: { x: COLUMN_GAP, y: 0 } },
        { id: 'b', position: { x: COLUMN_GAP + 40, y: ROW_GAP + 30 } },
        { id: 'new' },
      ],
      [link('sel', 'new')],
    );
    expect(pos.new.x).toBe(COLUMN_GAP);
    expect(pos.new.y).toBe(3 * ROW_GAP);
  });

  it('puts a node with two feeders beside the rightmost one', () => {
    const pos = placeUnplaced(
      [{ id: 'near', position: { x: 0, y: 0 } }, { id: 'far', position: { x: 700, y: 300 } }, { id: 'join' }],
      [link('near', 'join'), link('far', 'join')],
    );
    expect(pos.join).toEqual({ x: 700 + COLUMN_GAP, y: 300 });
  });

  it('places a chain of unplaced nodes feeder first, each beside the one before', () => {
    // Document order lists the chain backwards; the feeder is still placed first.
    const pos = placeUnplaced(
      [{ id: 'c' }, { id: 'b' }, { id: 'a', position: { x: 10, y: 20 } }],
      [link('a', 'b'), link('b', 'c')],
    );
    expect(pos.b).toEqual({ x: 10 + COLUMN_GAP, y: 20 });
    expect(pos.c).toEqual({ x: 10 + 2 * COLUMN_GAP, y: 20 });
  });

  it('gives a node with no feeder the first free grid cell', () => {
    const pos = placeUnplaced(
      [{ id: 'taken', position: { x: 40, y: 40 } }, { id: 'lonely' }],
      [],
    );
    expect(pos.lonely).toEqual({ x: 40, y: 40 + ROW_GAP });
  });

  it('puts no node on top of another over a mixed pipeline', () => {
    const nodes = [
      { id: 'sel', position: { x: 40, y: 40 } },
      { id: 'seg', position: { x: 360, y: 40 } },
      { id: 'quant', position: { x: 360, y: 240 } },
      { id: 'cyto' }, { id: 'tissue' }, { id: 'report' }, { id: 'lonely' }, { id: 'lonely2' },
    ];
    const pos = placeUnplaced(nodes, [
      link('sel', 'cyto'), link('sel', 'tissue'), link('seg', 'report'), link('quant', 'report'),
    ]);
    const all: Record<string, Pos> = { ...pos };
    for (const n of nodes) if (n.position) all[n.id] = n.position;
    expect(Object.keys(all)).toHaveLength(nodes.length);
    expect(overlaps(all)).toEqual([]);
  });
});
