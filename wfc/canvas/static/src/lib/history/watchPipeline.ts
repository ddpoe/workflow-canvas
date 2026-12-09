/**
 * History's "Watch in canvas": put a running pipeline on the canvas as if
 * the user had never left the builder.
 *
 * Loads the pipeline's editable document through the same route "Open in
 * canvas" uses, then reattaches through the same function
 * (`openPipeline.ts::reattachPipeline`): a pipeline still running is
 * attached (`dispatchAttach`), so node statuses come from the status route
 * on the poller's first tick, a running node streams its log, and the
 * Toolbar shows Stop; one that has ended since is restored, each node in
 * its end state. When the status cannot be read the canvas attaches as
 * before, and the poller's own retry and 404 handling apply. The status
 * route answers for any live pipeline, so this works for canvas and CLI
 * pipelines alike, and after a server restart.
 *
 * When the canvas is already watching (or ran) another pipeline that is
 * still running, the user is asked first; on yes the canvas switches and
 * the other pipeline keeps running, reachable again from History. Either
 * way, a canvas with nodes on it is replaced only after the usual
 * replace-the-canvas question.
 */
import { get } from 'svelte/store';
import { confirmReplaceIfDirty, loadIntoCanvas } from '../builder/pipeline.js';
import { pipelineName, runState, showFlash } from '../builder/stores.js';
import { confirmDialogState } from '../shared/uiState.js';
import { pipelineRunActor } from '../machines/root.js';
import { fetchPipelineForCanvas, reattachPipeline, type OpenOptions } from './openPipeline.js';

/** Ask whether to stop watching `current` and watch `target` instead. */
function confirmSwitchWatch(current: string, target: string): Promise<boolean> {
  return new Promise<boolean>(resolve => {
    confirmDialogState.set({
      variant: 'switch-watch',
      currentName: current,
      targetName: target,
      resolve: (proceed: boolean) => {
        confirmDialogState.set(null);
        resolve(proceed);
      },
    });
  });
}

/**
 * Watch the running pipeline `pipelineId` in the canvas.
 *
 * Args:
 *   pipelineId: The pipeline's id (also its job id on the status route).
 *   label: The pipeline's name, for the dialog and the flash.
 *   options: How it is opened (`openPipeline.ts`): an agent's draw, which
 *     the user already chose to load in the agent bar, asks nothing again.
 *
 * Returns:
 *   True when the pipeline is on the canvas (watched, or restored if it has
 *   ended); false when the user
 *   declined, the canvas was mid-submit, or the document could not load.
 */
export async function watchPipelineInCanvas(
  pipelineId: string,
  label: string,
  options: OpenOptions = {},
): Promise<boolean> {
  const current = pipelineRunActor.getSnapshot().context.jobId;
  if (get(runState).running) {
    if (current === pipelineId) {
      showFlash(`Already watching ${label}`, 'info');
      return true;
    }
    if (!current) {
      // Preflight or submit: the canvas's own run has no id to come back to yet.
      showFlash('The canvas is starting a run; try again once it has started.', 'error');
      return false;
    }
    const currentLabel = get(pipelineName) || current;
    if (!options.asked && !(await confirmSwitchWatch(currentLabel, label))) return false;
  }
  // Switching or not, the load replaces the canvas: unsaved edits are asked about.
  if (!options.asked && !(await confirmReplaceIfDirty(label))) return false;
  const json = await fetchPipelineForCanvas(pipelineId, options);
  if (!json) return false;
  // One undo step. The load resets the pipeline machine; reattach once that
  // reset has landed: watched while it runs, restored if it has ended.
  const loaded = await loadIntoCanvas(json);
  await reattachPipeline(pipelineId, label, json, loaded, 'watch');
  return true;
}
