/**
 * A load from History asks the canvas to fit the whole pipeline: Open in
 * Canvas and Watch in Canvas on a pipeline row, and Open lineage in Canvas
 * in the run detail panel, each leave a fit request once the pipeline is on
 * the canvas. A load whose document request fails, or one the user declines
 * at the replace question, asks for no fit.
 *
 * Drives the real rows, the real canvas stores and the real pipeline
 * machine; only `fetch` and the two document routes are stubbed.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, cleanup, fireEvent } from '@testing-library/svelte';
import { get } from 'svelte/store';
import type { PipelineJSON } from '../../shared/types';

const fetchPipelineDocument = vi.fn(async (_id: string): Promise<PipelineJSON> => DOC);
const fetchLineagePipeline = vi.fn(async (_runId: string): Promise<PipelineJSON> => DOC);

vi.mock('../historyApi.js', async importOriginal => ({
  ...(await importOriginal<typeof import('../historyApi.js')>()),
  fetchPipelineDocument: (id: string) => fetchPipelineDocument(id),
  fetchLineagePipeline: (runId: string) => fetchLineagePipeline(runId),
}));

import PipelineRow from '../PipelineRow.svelte';
import CanvasActions from '../CanvasActions.svelte';
import type { PipelineRowSummary } from '../historyStore';
import type { WfcRun } from '../historyApi';
import { dispatchReset } from '../../machines/root';
import { flashToast, nodes, pipelineName } from '../../builder/stores';
import { canvasPipelineId } from '../../builder/pipeline';
import { confirmDialogState, fitPipelineRequest } from '../../shared/uiState';

/** A pipeline of six chained steps. */
const DOC: PipelineJSON = {
  name: 'six steps',
  nodes: Array.from({ length: 6 }, (_, i) => ({
    id: `node_${i + 1}`, type: 'method', method: `step${i + 1}`, module: 'mod', params: {},
  })),
  links: Array.from({ length: 5 }, (_, i) => ({ source: `node_${i + 1}`, target: `node_${i + 2}` })),
  samples: [],
};

/** The status route answers "running" for any pipeline. */
const STATUS = { overall_status: 'running', thread_alive: true, node_states: {} };

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).startsWith('/api/workflow/status/')) {
      return { ok: true, status: 200, json: async () => STATUS };
    }
    return new Promise(() => {});
  }));
  fetchPipelineDocument.mockClear();
  fetchLineagePipeline.mockClear();
  fitPipelineRequest.set(false);
  confirmDialogState.set(null);
  flashToast.set(null);
  nodes.set([]);
  pipelineName.set('');
  canvasPipelineId.set(null);
});

afterEach(async () => {
  cleanup();
  dispatchReset();
  await new Promise(r => setTimeout(r, 0));
  vi.unstubAllGlobals();
});

function row(status: string): PipelineRowSummary {
  return {
    pipelineId: 'pipe-01',
    name: 'six steps',
    status,
    buckets: { ran: 6, cached: 0, failed: 0, cancelled: 0, running: 0, pending: 0 },
    sampleCount: 1,
    started: Date.now(),
    runs: [],
    draftMode: false,
    draftSteps: [],
    cleared: null,
  };
}

const RUN = { id: '7', method: 'step6' } as WfcRun;

/** Wait until the load has settled: its success or failure flash is up. */
async function settled(): Promise<void> {
  await vi.waitFor(() => {
    expect(get(flashToast)).not.toBeNull();
  });
}

/** Put a node on the canvas so the load meets the replace question. */
function canvasWithANode(): void {
  nodes.set([{ id: 'a', type: 'method', position: { x: 0, y: 0 }, data: {} } as never]);
}

/** Answer the replace-the-canvas question once it is open. */
async function answerReplace(proceed: boolean): Promise<void> {
  await vi.waitFor(() => {
    expect(get(confirmDialogState)?.variant).toBe('dirty-confirm');
  });
  get(confirmDialogState)!.resolve(proceed);
}

describe('a load from History asks the canvas to fit the whole pipeline', () => {
  it('after Open in Canvas on a pipeline row', async () => {
    const { getByRole } = render(PipelineRow, {
      props: { row: row('succeeded'), currentCanvasPipelineId: null },
    });
    await fireEvent.click(getByRole('button', { name: 'Open in Canvas ↗' }));
    await settled();

    expect(get(flashToast)).toMatchObject({ kind: 'success' });
    expect(get(nodes)).toHaveLength(6);
    expect(get(fitPipelineRequest)).toBe(true);
  });

  it('after Watch in Canvas on a running pipeline\'s row', async () => {
    const { getByTestId } = render(PipelineRow, {
      props: { row: row('running'), currentCanvasPipelineId: null },
    });
    await fireEvent.click(getByTestId('pipeline-watch'));
    await settled();

    expect(get(flashToast)?.message).toBe('Watching six steps in canvas');
    expect(get(nodes)).toHaveLength(6);
    expect(get(fitPipelineRequest)).toBe(true);
  });

  it('after Open lineage in Canvas in the run detail panel', async () => {
    const { getByRole } = render(CanvasActions, { props: { run: RUN } });
    await fireEvent.click(getByRole('button', { name: 'Open lineage in Canvas' }));
    await settled();

    expect(fetchLineagePipeline).toHaveBeenCalledWith('7');
    expect(get(flashToast)).toMatchObject({ kind: 'success' });
    expect(get(nodes)).toHaveLength(6);
    expect(get(fitPipelineRequest)).toBe(true);
  });
});

describe('a load from History that does not happen asks for no fit', () => {
  it('Open in Canvas whose document request fails', async () => {
    fetchPipelineDocument.mockRejectedValueOnce(new Error('API error 500: boom'));
    const { getByRole } = render(PipelineRow, {
      props: { row: row('succeeded'), currentCanvasPipelineId: null },
    });
    await fireEvent.click(getByRole('button', { name: 'Open in Canvas ↗' }));
    await settled();

    expect(get(flashToast)).toMatchObject({ kind: 'error' });
    expect(get(fitPipelineRequest)).toBe(false);
  });

  it('Watch in Canvas whose document request fails', async () => {
    fetchPipelineDocument.mockRejectedValueOnce(new Error('PIPELINE_DOCUMENT_NOT_FOUND'));
    const { getByTestId } = render(PipelineRow, {
      props: { row: row('running'), currentCanvasPipelineId: null },
    });
    await fireEvent.click(getByTestId('pipeline-watch'));
    await settled();

    expect(get(flashToast)).toMatchObject({ kind: 'error' });
    expect(get(fitPipelineRequest)).toBe(false);
  });

  it('Open lineage in Canvas whose request fails', async () => {
    fetchLineagePipeline.mockRejectedValueOnce(new Error('LINEAGE_RUN_NOT_FOUND'));
    const { getByRole } = render(CanvasActions, { props: { run: RUN } });
    await fireEvent.click(getByRole('button', { name: 'Open lineage in Canvas' }));
    await settled();

    expect(get(flashToast)).toMatchObject({ kind: 'error' });
    expect(get(fitPipelineRequest)).toBe(false);
  });

  it('Open in Canvas declined at the replace question', async () => {
    canvasWithANode();
    const { getByRole } = render(PipelineRow, {
      props: { row: row('succeeded'), currentCanvasPipelineId: null },
    });
    await fireEvent.click(getByRole('button', { name: 'Open in Canvas ↗' }));
    await answerReplace(false);
    await new Promise(r => setTimeout(r, 0));

    expect(fetchPipelineDocument).not.toHaveBeenCalled();
    expect(get(nodes).map(n => n.id)).toEqual(['a']);
    expect(get(fitPipelineRequest)).toBe(false);
  });
});
