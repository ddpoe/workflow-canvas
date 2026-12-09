/**
 * Where a node goes on the canvas.
 *
 * Two layouts, both pure: they take the document's nodes and links, return
 * positions and read no store.
 *
 * - `placeUnplaced` is a load's: a placed node stays where it was put, and a
 *   node with no position goes beside the node that feeds it, never on top of
 *   another node.
 * - `layoutByDepth` is Tidy's: left to right in pipeline order, each node one
 *   column right of its deepest parent, the nodes of a column stacked in
 *   document order.
 */

/** Horizontal distance between columns, wide enough for an expanded node. */
export const COLUMN_GAP = 320;
/** Vertical distance between the nodes of one column. */
export const ROW_GAP = 200;
const ORIGIN = { x: 40, y: 40 };

export interface LayoutNode {
  id: string;
  position?: { x: number; y: number };
}

export interface LayoutLink {
  source: string;
  target: string;
}

type Position = { x: number; y: number };

/**
 * Each node's depth: the length of the longest link path reaching it.
 *
 * A node no link reaches has depth 0. A cycle (never produced by a valid
 * pipeline) stops deepening after one pass per node rather than looping.
 *
 * Args:
 *     nodes: The document's nodes.
 *     links: The document's links; a link naming an unknown node is ignored.
 *
 * Returns:
 *     The depth of every node, by id.
 */
export function depthOf(nodes: LayoutNode[], links: LayoutLink[]): Record<string, number> {
  const ids = new Set(nodes.map(n => n.id));
  const depth: Record<string, number> = {};
  for (const n of nodes) depth[n.id] = 0;
  // Longest path by relaxation: at most one pass per node settles any DAG.
  for (let pass = 0; pass < nodes.length; pass++) {
    let changed = false;
    for (const l of links) {
      if (!ids.has(l.source) || !ids.has(l.target)) continue;
      if (depth[l.target] < depth[l.source] + 1) {
        depth[l.target] = depth[l.source] + 1;
        changed = true;
      }
    }
    if (!changed) break;
  }
  return depth;
}

/**
 * Positions for the nodes that have none, by depth.
 *
 * A node with two parents sits one column right of the deeper one; a node no
 * link reaches is in the first column. Depth counts every node, placed or
 * not, so an unplaced node still lands to the right of a placed parent's
 * column. Tidy passes every node without its position, so all are laid out.
 *
 * Args:
 *     nodes: The document's nodes, in document order.
 *     links: The document's links.
 *
 * Returns:
 *     A position per node id that had no position; placed nodes are absent.
 */
export function layoutByDepth(
  nodes: LayoutNode[],
  links: LayoutLink[],
): Record<string, Position> {
  const depth = depthOf(nodes, links);
  const out: Record<string, Position> = {};
  const rowsUsed: Record<number, number> = {};
  for (const n of nodes) {
    if (n.position) continue;
    const col = depth[n.id];
    const row = rowsUsed[col] ?? 0;
    rowsUsed[col] = row + 1;
    out[n.id] = { x: ORIGIN.x + col * COLUMN_GAP, y: ORIGIN.y + row * ROW_GAP };
  }
  return out;
}

/** Whether `p` is closer than one column and one row to any taken position. */
function overlapsAny(p: Position, taken: Position[]): boolean {
  return taken.some(t => Math.abs(t.x - p.x) < COLUMN_GAP && Math.abs(t.y - p.y) < ROW_GAP);
}

/**
 * Positions for the nodes that have none, leaving every placed node where it is.
 *
 * Nodes are placed feeders first (by depth, then document order). A node
 * goes beside the rightmost of its positioned feeders: one column to its
 * right, at its height, stepping down one row at a time until it overlaps no
 * node. A node with no feeder takes the first free cell of the grid's first
 * column. Two positions overlap when they are closer than one column and one
 * row, so no node is drawn on top of another.
 *
 * Args:
 *     nodes: The document's nodes, in document order; a node with a
 *         `position` is placed.
 *     links: The document's links.
 *
 * Returns:
 *     A position per node id that had no position; placed nodes are absent.
 */
export function placeUnplaced(
  nodes: LayoutNode[],
  links: LayoutLink[],
): Record<string, Position> {
  const depth = depthOf(nodes, links);
  const at: Record<string, Position> = {};
  const taken: Position[] = [];
  for (const n of nodes) {
    if (!n.position) continue;
    at[n.id] = n.position;
    taken.push(n.position);
  }
  const order = nodes
    .map((n, i) => ({ n, i }))
    .filter(({ n }) => !n.position)
    .sort((a, b) => depth[a.n.id] - depth[b.n.id] || a.i - b.i)
    .map(({ n }) => n);

  const out: Record<string, Position> = {};
  for (const n of order) {
    let feeder: Position | null = null;
    for (const l of links) {
      const p = l.target === n.id ? at[l.source] : undefined;
      if (p && (!feeder || p.x > feeder.x)) feeder = p;
    }
    // Beside the feeder, or the top of the grid's first column; then down.
    let pos: Position = feeder ? { x: feeder.x + COLUMN_GAP, y: feeder.y } : { ...ORIGIN };
    while (overlapsAny(pos, taken)) pos = { x: pos.x, y: pos.y + ROW_GAP };
    at[n.id] = pos;
    taken.push(pos);
    out[n.id] = pos;
  }
  return out;
}
