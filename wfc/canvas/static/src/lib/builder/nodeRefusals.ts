/**
 * The server's refusals, shown on the nodes they name.
 *
 * Validate and Run go to the server, which decides whether a document may
 * run. A refusal that names a node -- a param its contract no longer
 * declares, a wrong-typed value, a link to an undeclared slot, a required
 * input nothing is connected to -- is shown on that node and in the
 * Inspector until the next Validate or Run, for the user to fix. Nothing
 * here checks the document or changes it: the messages are the server's.
 *
 * Every refusal arrives carrying the nodes it names as data (Validate's
 * ``refusals``, the run route's ``draft_refused`` entries): the node it is
 * about (``nodeId``), a link's other end (``otherNodeId``), and its words
 * after the node's label in parts, each node they name a ``nodeId``
 * (``messageParts``). The canvas names every node by its label and reads no
 * node from the words.
 */
import { get, writable } from 'svelte/store';
import { nodes, selectedNodeId, updateNodeData } from './stores.js';
import { centerOnNodeRequest } from '../shared/uiState.js';
import type { RefusalLine, RefusalPart } from '../shared/types.js';

/**
 * A server refusal with the nodes it names, as the validate route's
 * ``VerdictRefusal`` and the run route's ``DraftRefusal`` carry it. A refusal
 * about the whole document has no ``nodeId``.
 */
export type NodeRefusal = RefusalLine;

/** The canvas's nodes as the label helpers read them. */
type LabelledNodes = readonly { id: string; data: { label?: string; method?: string } }[];

/**
 * A banner line for one server refusal: its words, the nodes it names and
 * its canvas parts, as the server sent them.
 *
 * Args:
 *     r: The refusal as the server sent it.
 *
 * Returns:
 *     The line.
 */
export function refusalLine(r: NodeRefusal): RefusalLine {
  return {
    message: r.message,
    nodeId: r.nodeId ?? null,
    otherNodeId: r.otherNodeId ?? null,
    messageParts: r.messageParts ?? [],
  };
}

/**
 * A refusal as a node keeps it: the server's line without the node it is
 * about (the node holding it is that node).
 *
 * Args:
 *     r: The refusal as the server sent it.
 *
 * Returns:
 *     Its words, canvas parts and other end.
 */
function toNodeLine(r: NodeRefusal): RefusalLine {
  return {
    message: r.message,
    otherNodeId: r.otherNodeId ?? null,
    messageParts: r.messageParts ?? [],
  };
}

/**
 * Group the server's refusals by the node each names.
 *
 * Args:
 *     refusals: Refusals as the server sent them; one naming no node is
 *         left out.
 *
 * Returns:
 *     Each named node's refusals, in the order given, without repeats.
 */
export function refusalsByNode(
  refusals: readonly NodeRefusal[] = [],
): Record<string, RefusalLine[]> {
  const out: Record<string, RefusalLine[]> = {};
  for (const r of refusals) {
    if (!r.nodeId) continue;
    const list = (out[r.nodeId] ??= []);
    if (!list.some(l => l.message === r.message)) list.push(toNodeLine(r));
  }
  return out;
}

/**
 * The name a banner line shows for the node a refusal names: the node's
 * label, else its method, else its id (a node no longer on the canvas).
 *
 * Args:
 *     nodeId: The node the refusal names.
 *     onCanvas: The canvas's nodes (the ``nodes`` store's value).
 *
 * Returns:
 *     The label to show.
 */
export function refusedNodeLabel(
  nodeId: string,
  onCanvas: LabelledNodes = get(nodes),
): string {
  const node = onCanvas.find(n => n.id === nodeId);
  return node?.data.label || node?.data.method || nodeId;
}

/**
 * A refusal's words as the canvas shows them after its node's label: text,
 * or a node it names. A refusal the server sent no parts for shows its whole
 * message.
 *
 * Args:
 *     line: The refusal.
 *
 * Returns:
 *     The pieces in order.
 */
export function refusalParts(line: RefusalLine): RefusalPart[] {
  return line.messageParts?.length ? line.messageParts : [{ text: line.message, nodeId: null }];
}

/**
 * A refusal's canvas words as one string, each node named by its label (a
 * node's tooltip, which can hold no buttons).
 *
 * Args:
 *     line: The refusal.
 *     onCanvas: The canvas's nodes (the ``nodes`` store's value).
 *
 * Returns:
 *     The words.
 */
export function refusalText(line: RefusalLine, onCanvas: LabelledNodes = get(nodes)): string {
  return refusalParts(line)
    .map(p => (p.nodeId ? refusedNodeLabel(p.nodeId, onCanvas) : (p.text ?? '')))
    .join('');
}

/**
 * Select the node a banner line names and bring it into view, as a click
 * on the node itself selects it.
 *
 * Args:
 *     nodeId: The node to select; one no longer on the canvas is ignored.
 */
export function selectRefusedNode(nodeId: string): void {
  if (!get(nodes).some(n => n.id === nodeId)) return;
  nodes.update(ns => ns.map(n => (n.selected ?? false) === (n.id === nodeId) ? n : { ...n, selected: n.id === nodeId }));
  selectedNodeId.set(nodeId);
  centerOnNodeRequest.set(nodeId);
}

/**
 * The nodes the banner line under the pointer names: its node, and a link
 * refusal's other end. The canvas highlights them, so two nodes sharing a
 * label are told apart.
 */
export const refusalHighlight = writable<ReadonlySet<string>>(new Set());

/**
 * Highlight the nodes a banner line names while the pointer is on it.
 *
 * Args:
 *     line: The line under the pointer; ``null`` (the pointer left it)
 *         clears the highlight.
 */
export function highlightRefusal(line: Pick<RefusalLine, 'nodeId' | 'otherNodeId'> | null): void {
  const ids = [line?.nodeId, line?.otherNodeId].filter((id): id is string => !!id);
  refusalHighlight.set(new Set(ids));
}

/** Remove every node's refusals (a new Validate or Run is starting). */
export function clearRefusals(): void {
  refusalHighlight.set(new Set());
  for (const n of get(nodes)) {
    if (n.data.refusals?.length) updateNodeData(n.id, { refusals: undefined });
  }
}

/**
 * Show the server's refusals on the nodes they name; every other node's
 * refusals are cleared.
 *
 * Args:
 *     byNode: Refusals by node id, as ``refusalsByNode`` groups them.
 */
export function showRefusals(byNode: Record<string, RefusalLine[]>): void {
  for (const n of get(nodes)) {
    const mine = byNode[n.id];
    if (mine?.length) updateNodeData(n.id, { refusals: [...mine] });
    else if (n.data.refusals?.length) updateNodeData(n.id, { refusals: undefined });
  }
}
