/**
 * History's "Open in Canvas": put a pipeline's editable document on the
 * canvas, as one undo step, take on the pipeline's id, and show how the
 * pipeline last ran.
 *
 * Functions rather than a row's handler, so every caller that opens a
 * pipeline by id (the History row, an agent's draw by pipeline id) runs the
 * same code. Watch in Canvas (`watchPipeline.ts`) loads and reattaches
 * through the same functions.
 */
import { get } from 'svelte/store';
import { fetchPipelineDocument, fetchPipelineStatus } from './historyApi.js';
import {
  confirmReplaceIfDirty, loadIntoCanvas, canvasPipelineId, type LoadedPipeline,
} from '../builder/pipeline.js';
import { canvasGeneration, showFlash } from '../builder/stores.js';
import { fitPipelineRequest } from '../shared/uiState.js';
import {
  dispatchAttach, dispatchRestore, jobIdMirrorSettled, pipelineRunActor,
} from '../machines/root.js';
import type { BackendNodeState } from '../machines/services.js';
import type { PipelineJSON } from '../shared/types.js';

/**
 * How a pipeline is opened: as the user's own load, or as an agent's draw.
 *
 * Attributes:
 *   asked: True when the user already chose to load it, in the agent bar;
 *       no dialog asks again. The user's own loads leave it unset.
 *   prepare: Changes the document before it loads (a draw keeps the
 *       Builder's positions for the nodes it already has).
 */
export interface OpenOptions {
  asked?: boolean;
  prepare?: (doc: PipelineJSON) => PipelineJSON;
}

/**
 * Fetch the pipeline's editable document for the canvas, prepared as asked.
 *
 * Open and Watch in Canvas both load through here, so a pipeline whose
 * document cannot load says so in one wording either way.
 *
 * Args:
 *   pipelineId: The pipeline's id.
 *   options: How it is opened; `prepare` changes the document first.
 *
 * Returns:
 *   The document to load, or null after flashing why it could not load.
 */
export async function fetchPipelineForCanvas(
  pipelineId: string,
  options: OpenOptions = {},
): Promise<PipelineJSON | null> {
  try {
    const json = await fetchPipelineDocument(pipelineId);
    return options.prepare ? options.prepare(json) : json;
  } catch (err) {
    const code = err instanceof Error ? err.message : String(err);
    showFlash(
      code === 'PIPELINE_DOCUMENT_NOT_FOUND'
        ? 'Pipeline document not available — this pipeline never reached the run-generation stage.'
        : `Failed to load pipeline: ${code}`,
      'error',
    );
    return null;
  }
}

/** Why Open kept the document only, in the flash's words. */
const UNREAD_REASON = {
  no_record: 'the server has no record of it',
  no_answer: 'the server did not answer',
  mismatch: 'its steps do not match this document',
} as const;

/** How long the document-only flash stays up. */
const UNREAD_FLASH_MS = 6000;

/** The document's method nodes: those that get a run actor. System nodes do not count. */
function methodNodeIds(doc: PipelineJSON): Set<string> {
  return new Set(
    doc.nodes.filter(n => n.type === undefined || n.type === 'method').map(n => n.id),
  );
}

/**
 * Whether the status answer is about the document's steps: every node it
 * states is a method node of the document, and every method node of the
 * document is stated. A node id the answer states that is a system node of
 * the document is not counted either way.
 *
 * Args:
 *   doc: The document loaded onto the canvas.
 *   nodeStates: The status answer's node states, keyed by node id.
 *
 * Returns:
 *   True when the two name the same method nodes.
 */
export function statusMatchesDocument(
  doc: PipelineJSON,
  nodeStates: Record<string, unknown>,
): boolean {
  const methods = methodNodeIds(doc);
  const system = new Set(doc.nodes.map(n => n.id).filter(id => !methods.has(id)));
  const stated = Object.keys(nodeStates).filter(id => !system.has(id));
  return stated.length === methods.size && stated.every(id => methods.has(id));
}

/** How a loaded pipeline is reattached when its status cannot be read. */
export type ReattachMode = 'open' | 'watch';

/**
 * How many runs the canvas's pipeline machine has started, attached to or
 * restored. Each of those counts one, so a change means the machine has
 * moved on to another run.
 */
function machineRuns(): number {
  return pipelineRunActor.getSnapshot().context.runCount;
}

/**
 * Put the canvas back on the pipeline whose document was just loaded.
 *
 * Open in Canvas, Watch in Canvas and an agent's draw by pipeline id all end
 * here, after the load has settled and its reset has landed. The status is
 * read once: a pipeline still running is attached (watched); an ended one
 * is restored, each node showing how it ended, when the answer names the
 * document's method nodes exactly, and otherwise the document is kept on its
 * own, with a flash saying its steps do not match. When the status cannot be
 * read, Open keeps the document only and says why; Watch attaches as it
 * always has, so the poller's own retry and 404 handling apply. In every
 * branch the canvas's pipeline id ends as `pipelineId`, and the load's own
 * notice about links it left out stays up in place of the flash.
 *
 * A run that starts on the canvas while the status is read (the user clicks
 * Run) wins: nothing is sent to the machine, the pipeline id is not taken
 * on and no flash is raised.
 *
 * Args:
 *   pipelineId: The loaded pipeline's id.
 *   label: The pipeline's name, for the flash.
 *   doc: The document just loaded onto the canvas.
 *   loaded: What the load returned.
 *   mode: Which action loaded it: `open` or `watch`.
 */
export async function reattachPipeline(
  pipelineId: string,
  label: string,
  doc: PipelineJSON,
  loaded: LoadedPipeline,
  mode: ReattachMode,
): Promise<void> {
  // The pipeline is on the canvas: bring all of it into view.
  fitPipelineRequest.set(true);
  const generation = get(canvasGeneration);
  const runsBefore = machineRuns();
  const read = await fetchPipelineStatus(pipelineId);
  // Something else was loaded (or undone to) while the status was read: the
  // answer is not about the canvas any more.
  if (get(canvasGeneration) !== generation) return;
  // A run started on the canvas while the status was read: it is the user's.
  if (machineRuns() !== runsBefore) return;
  let flash: { message: string; kind: 'success' | 'info'; durationMs?: number };
  if (read.ok && read.status.thread_alive) {
    dispatchAttach(pipelineId, doc);
    flash = { message: `Watching ${label} in canvas`, kind: 'success' };
  } else if (read.ok && statusMatchesDocument(doc, read.status.node_states)) {
    dispatchRestore(
      pipelineId, doc, read.status.node_states as Record<string, BackendNodeState>,
    );
    flash = { message: `Loaded ${label} into canvas with its last run`, kind: 'success' };
  } else if (!read.ok && mode === 'watch') {
    dispatchAttach(pipelineId, doc);
    flash = { message: `Watching ${label} in canvas`, kind: 'success' };
  } else {
    const why = read.ok ? UNREAD_REASON.mismatch : UNREAD_REASON[read.why];
    flash = {
      message: `Loaded ${label} into canvas; its last run could not be read: ${why}`,
      kind: 'info',
      // A sentence with its reason: long enough to read.
      durationMs: UNREAD_FLASH_MS,
    };
  }
  // Take on the pipeline's identity once the machine's own id mirror has
  // landed, so the reset's late write cannot clear it. pipeline.json carries
  // no pipeline_id field; the pipeline's directory name is the authoritative
  // source. A run started while the mirror caught up is the user's, as above.
  const runsSent = machineRuns();
  await jobIdMirrorSettled();
  if (machineRuns() !== runsSent) return;
  canvasPipelineId.set(pipelineId);
  if (loaded.leftOut.length === 0) showFlash(flash.message, flash.kind, flash.durationMs);
}

/**
 * Open the pipeline `pipelineId` in the canvas.
 *
 * The canvas shows how the pipeline last ran when that can be read: still
 * running, it is watched; ended, each node shows its end state
 * (`reattachPipeline`).
 *
 * Args:
 *   pipelineId: The pipeline's id.
 *   label: The pipeline's name, for the dialog and the flash.
 *   options: How it is opened; the user's own load passes none.
 *
 * Returns:
 *   True when the pipeline is on the canvas; false when the user declined
 *   or the document could not load.
 */
export async function openPipelineInCanvas(
  pipelineId: string,
  label: string,
  options: OpenOptions = {},
): Promise<boolean> {
  if (!options.asked && !(await confirmReplaceIfDirty(label))) return false;
  const json = await fetchPipelineForCanvas(pipelineId, options);
  if (!json) return false;
  // One undo step; it settles once the load's reset has landed.
  const loaded = await loadIntoCanvas(json);
  await reattachPipeline(pipelineId, label, json, loaded, 'open');
  return true;
}
