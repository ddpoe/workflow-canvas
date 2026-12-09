/**
 * A tab takes an agent's draw (wfc-mcp catalog cases 20, 24): the stamps are
 * compared live, so an edit inside the push delay is a change; a draw loaded
 * without asking is answered with the Builder after it, and with Tidy after a
 * draw on it is two undo steps.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { get } from 'svelte/store';
import { nodes, pipelineName } from '../stores';
import { canvasPipelineId, exportPipeline, loadIntoCanvas } from '../pipeline';
import { undo, canUndo } from '../undo';
import { builderStamp, type DrawEvent } from '../agentDraw';
import { agentDrawBar, dismissShownDraw, loadShownDraw, receiveDraw } from '../agentSession';
import { runs } from '../../history/historyStore';
import type { WfcRun } from '../../history/historyApi';
import { confirmDialogState, stillRunningNotice } from '../../shared/uiState';
import type { PipelineJSON } from '../../shared/types';

const FIRST: PipelineJSON = {
  name: 'first',
  nodes: [
    { id: 'a_1', type: 'method', method: 'm', module: 'mod', params: {}, position: { x: 600, y: 400 } },
  ],
  links: [],
  samples: [],
} as PipelineJSON;

const DRAWN: PipelineJSON = {
  name: 'drawn',
  nodes: [
    { id: 'a_1', type: 'method', method: 'm', module: 'mod', params: {}, position: { x: 0, y: 0 } },
    { id: 'n_2', type: 'method', method: 'm', module: 'mod', params: {} },
  ],
  links: [{ source: 'a_1', target: 'n_2' }],
  samples: [],
} as PipelineJSON;

let settings = { load_without_asking: false, always_allow: false, tidy_after_draw: true, path: '/home/.wfc/settings.toml' };
const answers: { url: string; body: Record<string, unknown> }[] = [];

function draw(id: string, stamp: string | null): DrawEvent {
  return { type: 'draw', drawId: id, tabId: 't', stamp, source: 'document', document: DRAWN };
}

beforeEach(async () => {
  answers.length = 0;
  agentDrawBar.set(null);
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.includes('/answer')) answers.push({ url, body: JSON.parse(String(init?.body)) });
    // Open in Canvas reads a pipeline's document: p_done is DRAWN.
    const body = url.endsWith('/api/canvas/settings') ? settings
      : url.endsWith('/api/workflow/p_done/editable') ? DRAWN : { ok: true };
    return new Response(JSON.stringify(body), { status: 200 });
  }));
  let guard = 0;
  while (canUndo() && guard++ < 100) undo();
  runs.set([]);
  canvasPipelineId.set(null);
  confirmDialogState.set(null);
  await loadIntoCanvas(FIRST);
  stillRunningNotice.set(null);
});

afterEach(() => vi.unstubAllGlobals());

describe('a draw reaching the tab', () => {
  it('counts an edit made after the last push as a change, and warns', async () => {
    settings = { ...settings, load_without_asking: true, always_allow: false };
    const read = builderStamp(exportPipeline());
    // An edit inside the 300 ms push delay: the server still holds `read`.
    pipelineName.set('edited');

    await receiveDraw(draw('d-edit', read));

    const shown = get(agentDrawBar);
    expect(shown?.draw.drawId).toBe('d-edit');
    expect(get(nodes).map(n => n.id)).toEqual(['a_1']);
    await dismissShownDraw();
    expect(answers[0].body).toMatchObject({ outcome: 'dismissed', changed: true });
  });

  it('loads without asking, answers with the Builder after, and is two undo steps with Tidy', async () => {
    settings = { ...settings, load_without_asking: true, tidy_after_draw: true };
    await receiveDraw(draw('d-load', builderStamp(exportPipeline())));

    expect(get(agentDrawBar)).toBeNull();
    expect(get(nodes).map(n => n.id)).toEqual(['a_1', 'n_2']);
    const answer = answers[0].body;
    expect(answer.outcome).toBe('loaded_without_asking');
    expect(answer.changed).toBe(false);
    expect((answer.document as PipelineJSON).name).toBe('drawn');
    expect(answer.stamp).toBe(builderStamp(exportPipeline()));

    undo();  // the Tidy
    expect(get(nodes).find(n => n.id === 'a_1')!.position).toEqual({ x: 600, y: 400 });
    expect(get(pipelineName)).toBe('drawn');
    undo();  // the draw
    expect(get(pipelineName)).toBe('first');
    expect(get(nodes).map(n => n.id)).toEqual(['a_1']);
  });
});

describe('a draw over a running pipeline, and a draw by pipeline id (case 26)', () => {
  it('shows the bar with the pipeline still running, and the load names it in the notice', async () => {
    settings = { ...settings, load_without_asking: false };
    runs.set([{ id: 'r1', pipelineId: 'p_run', status: 'running' } as WfcRun]);
    canvasPipelineId.set('p_run');

    await receiveDraw(draw('d-over-running', builderStamp(exportPipeline())));

    expect(get(agentDrawBar)?.running).toEqual({ pipelineId: 'p_run', label: 'first' });
    await loadShownDraw();
    expect(get(nodes).map(n => n.id)).toEqual(['a_1', 'n_2']);
    expect(get(stillRunningNotice)).toEqual({ pipelineId: 'p_run', label: 'first' });
    // A drawn document is not a submitted pipeline.
    expect(get(canvasPipelineId)).toBeNull();
    expect(answers[0].body).toMatchObject({ outcome: 'loaded_from_bar', changed: false });
  });

  it('opens a pipeline drawn by id over the user\'s pipeline, asking nothing, keeping placed nodes where they are', async () => {
    settings = { ...settings, load_without_asking: false, tidy_after_draw: false };
    const byId: DrawEvent = {
      type: 'draw', drawId: 'd-by-id', tabId: 't', stamp: builderStamp(exportPipeline()),
      source: 'pipeline', pipelineId: 'p_done', running: false,
    };

    await receiveDraw(byId);
    expect(get(agentDrawBar)?.label).toBe('p_done');
    await loadShownDraw();

    expect(get(confirmDialogState)).toBeNull();
    expect(get(nodes).map(n => n.id)).toEqual(['a_1', 'n_2']);
    expect(get(nodes).find(n => n.id === 'a_1')!.position).toEqual({ x: 600, y: 400 });
    expect(get(canvasPipelineId)).toBe('p_done');
    expect(answers[0].body).toMatchObject({ outcome: 'loaded_from_bar', changed: false });
  });
});
