/**
 * Undo/redo history for canvas state.
 *
 * A snapshot holds the whole pipeline as the Builder shows it: nodes, edges,
 * the pipeline's name, its variables and its bindings, as plain JSON, and
 * which pipeline the canvas holds (`canvasPipelineId`). One
 * user action that changes the pipeline is one snapshot, pushed before the
 * change; a pipeline load or Tidy is one too. Dragging a node records none.
 */
import { get } from 'svelte/store';
import {
  nodes, edges, pipelineName, pipelineVariables, canvasGeneration, newCanvasGeneration, clearRunState,
  canvasPipelineId,
} from './stores.js';
import type { BoundVariablesMap } from './compile.js';

interface Snapshot {
  nodes: string;  // JSON-serialized
  edges: string;
  /** The pipeline's name. */
  name: string;
  /** The pipeline's variables, JSON-serialized. */
  variables: string;
  /** Which parameter rows are bound to which variable, JSON-serialized. */
  bindings: string;
  /** The canvas generation the snapshot was taken on. */
  generation: number;
  /** The canvas's pipeline id (`canvasPipelineId`): which pipeline the canvas holds. */
  pipelineId: string | null;
}

/** How the undo stack reads and puts back the canvas's bindings. */
interface BindingsAccess {
  read: () => BoundVariablesMap;
  write: (bindings: BoundVariablesMap) => void;
}

const undoStack: Snapshot[] = [];
const redoStack: Snapshot[] = [];
const MAX_HISTORY = 50;
let paused = false;
let bindingsAccess: BindingsAccess | null = null;

/**
 * Tell the undo stack how to read and restore the canvas's bindings.
 *
 * The bindings live with the parameter editors (`pipeline.ts` collects them),
 * which this module cannot import without a load-time cycle through
 * `stores.ts`; `pipeline.ts` hands its two functions over when it loads.
 * Until then a snapshot holds no bindings.
 *
 * Args:
 *     read: Every binding on the canvas, by row key.
 *     write: Put a snapshot's bindings back, for the rows to take on spawn.
 */
export function setBindingsAccess(
  read: () => BoundVariablesMap,
  write: (bindings: BoundVariablesMap) => void,
): void {
  bindingsAccess = { read, write };
}

function takeSnapshot(): Snapshot {
  return {
    nodes: JSON.stringify(get(nodes)),
    edges: JSON.stringify(get(edges)),
    name: get(pipelineName),
    variables: JSON.stringify(get(pipelineVariables)),
    bindings: JSON.stringify(bindingsAccess?.read() ?? {}),
    generation: get(canvasGeneration),
    pipelineId: get(canvasPipelineId),
  };
}

/**
 * Put a snapshot back on the canvas.
 *
 * A snapshot from another canvas generation (an undo or redo across a
 * pipeline load or Clear) replaces the canvas, so it starts a new
 * generation and clears the run state, as the load did: state kept for the
 * rows of the canvas being left, such as an unlocked row's draft, is
 * dropped, and the canvas stops watching a run (the run itself goes on). The
 * other snapshots of the restored canvas move to the new generation with it,
 * so a later undo within that canvas keeps its kept drafts.
 *
 * Args:
 *     snap: The snapshot to restore.
 */
function restoreSnapshot(snap: Snapshot): void {
  paused = true;
  const replaces = snap.generation !== get(canvasGeneration);
  if (replaces) {
    const before = snap.generation;
    newCanvasGeneration();
    const now = get(canvasGeneration);
    for (const s of [...undoStack, ...redoStack]) if (s.generation === before) s.generation = now;
  }
  pipelineName.set(snap.name);
  pipelineVariables.set(JSON.parse(snap.variables));
  bindingsAccess?.write(JSON.parse(snap.bindings));
  nodes.set(JSON.parse(snap.nodes));
  edges.set(JSON.parse(snap.edges));
  if (replaces) void clearRunState();
  canvasPipelineId.set(snap.pipelineId);
  paused = false;
}

/** Call before a mutation to push the current state onto the undo stack. */
export function pushState(): void {
  if (paused) return;
  undoStack.push(takeSnapshot());
  if (undoStack.length > MAX_HISTORY) undoStack.shift();
  redoStack.length = 0;  // clear redo on new action
}

export function undo(): void {
  if (undoStack.length === 0) return;
  redoStack.push(takeSnapshot());
  const prev = undoStack.pop()!;
  restoreSnapshot(prev);
}

export function redo(): void {
  if (redoStack.length === 0) return;
  undoStack.push(takeSnapshot());
  const next = redoStack.pop()!;
  restoreSnapshot(next);
}

export function canUndo(): boolean { return undoStack.length > 0; }
export function canRedo(): boolean { return redoStack.length > 0; }

/** Set up keyboard shortcuts for undo/redo. */
export function initKeyboardShortcuts(): void {
  window.addEventListener('keydown', (e: KeyboardEvent) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'z' && !e.shiftKey) {
      e.preventDefault();
      undo();
    }
    if ((e.ctrlKey || e.metaKey) && (e.key === 'y' || (e.key === 'z' && e.shiftKey))) {
      e.preventDefault();
      redo();
    }
  });
}
