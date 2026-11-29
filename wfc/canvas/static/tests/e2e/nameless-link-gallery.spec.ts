/**
 * A loaded nameless link (one that names no input), photographed for review.
 *
 *   - Into `summarize`, which declares one input (`cells`): the edge ends at
 *     that input, and the Inspector lists the upstream under it.
 *   - Into `annotate`, which declares `reference` and `data`: no edge is
 *     drawn into it, and an error flash names the link and the method's
 *     inputs.
 *
 * Each document is loaded the way `?pipeline=demo` loads one (fetch, wait for
 * the modules, `loadPipeline`), so the nodes carry their registered inputs.
 *
 * Every assertion runs on every run; the PNGs are written only when the
 * gallery is asked for (`CAPTURE_GALLERY`, see playwright.config.ts). They go
 * to `tests/e2e/gallery/nameless-link/`, or to the folder `PW_GALLERY_OUT`
 * names when it is set.
 */
import { expect, test, type Page } from '@playwright/test';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import { CAPTURE_GALLERY } from '../../playwright.config';

const OUT = process.env.PW_GALLERY_OUT
  ? path.resolve(process.env.PW_GALLERY_OUT)
  : path.join(path.dirname(fileURLToPath(import.meta.url)), 'gallery', 'nameless-link');

/** A selector feeding `measure`, which feeds `target` through a nameless link. */
function pipelineInto(target: string) {
  return {
    name: 'nameless-link',
    nodes: [
      { id: 'node_1', type: 'input_selector', method: '', module: '', params: {}, samples: ['plate_01'], source: 'registered', fan_mode: 'out', keep_going: true, position: { x: 0, y: 150 } },
      { id: 'node_2', type: 'method', method: 'measure', module: 'imaging', params: {}, position: { x: 240, y: 150 } },
      { id: 'node_3', type: 'method', method: target, module: 'imaging', params: {}, position: { x: 520, y: 150 } },
    ],
    links: [
      { source: 'node_1', target: 'node_2', source_slot: 'output', target_slot: 'data' },
      // The link under test: it names the output it leaves and no input.
      { source: 'node_2', target: 'node_3', source_slot: 'cells' },
    ],
    samples: ['plate_01'],
  };
}

/** A method as `/api/modules` lists it: its contract and its one version. */
function registered(contract: Record<string, unknown>, identity: string) {
  const full = { ...contract, executor: 'python' };
  return {
    ...full,
    env: 'container:base',
    versions: [{
      label: 1,
      identity: identity.repeat(40),
      registered_at: '2026-10-01T09:00:00Z',
      env: 'container:base',
      newest: true,
      ...full,
    }],
  };
}

const CELL_COLUMNS = ['cell_id', 'area', 'intensity'];

const MODULES = {
  imaging: {
    description: 'Imaging',
    methods: {
      measure: registered({
        inputs: { data: { type: 'csv', required: true } },
        outputs: { cells: { type: 'csv', options: { fixed: CELL_COLUMNS } } },
        params_schema: {},
      }, '1'),
      summarize: registered({
        inputs: { cells: { type: 'csv', required: true } },
        outputs: { summary: { type: 'csv' } },
        params_schema: { column: { type: 'str', options_from: 'cells' } },
      }, '2'),
      annotate: registered({
        inputs: { reference: { type: 'csv', required: false }, data: { type: 'csv', required: true } },
        outputs: { annotated: { type: 'csv' } },
        params_schema: {},
      }, '3'),
    },
  },
};

async function openLoadedDocument(page: Page, target: string, edgeCount: number): Promise<void> {
  const pipeline = pipelineInto(target);
  await page.setViewportSize({ width: 1280, height: 720 });
  const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/pipelines/demo', route => route.fulfill(json(pipeline)));
  await page.route('**/api/modules', route => route.fulfill(json(MODULES)));
  await page.route('**/api/samples', route => route.fulfill(json(pipeline.samples)));
  await page.route('**/api/dev/status', route => route.fulfill(json({ dev: false })));
  await page.route('**/api/contracts/*/output_options', route => route.fulfill(json({
    fixed: CELL_COLUMNS, built: [], patterns: [], all: CELL_COLUMNS,
  })));
  await page.goto('/?pipeline=demo');
  await expect(page.locator('.svelte-flow__node')).toHaveCount(3, { timeout: 15_000 });
  await expect(page.locator('.svelte-flow__edge')).toHaveCount(edgeCount);
  // The Runs Preview opens over the lower half of the canvas; closed, every
  // node and edge is in view.
  await page.locator('.close-btn[title="Close"]').click();
  await expect(page.locator('.svelte-flow__node[data-id="node_3"]')).toBeInViewport({ ratio: 1 });
}

/** Where on screen the edge's path ends: the target end of the link. */
async function edgeEnd(page: Page, edgeId: string): Promise<{ x: number; y: number }> {
  return page.locator(`.svelte-flow__edge[data-id="${edgeId}"] .svelte-flow__edge-path`).evaluate((el) => {
    const edgePath = el as SVGPathElement;
    const end = edgePath.getPointAtLength(edgePath.getTotalLength());
    const onScreen = new DOMPoint(end.x, end.y).matrixTransform(edgePath.getScreenCTM()!);
    return { x: onScreen.x, y: onScreen.y };
  });
}

/** The distance from a point to the centre of a node's input handle. */
async function distanceToInput(
  page: Page, point: { x: number; y: number }, nodeId: string, input: string,
): Promise<number> {
  const handle = page.locator(
    `.svelte-flow__node[data-id="${nodeId}"] .svelte-flow__handle.target[data-handleid="${input}"]`,
  );
  await expect(handle).toBeVisible();
  const box = (await handle.boundingBox())!;
  return Math.hypot(point.x - (box.x + box.width / 2), point.y - (box.y + box.height / 2));
}

test('a loaded nameless link into a one-input method ends at that input, and the Inspector lists its upstream there', async ({ page }) => {
  await openLoadedDocument(page, 'summarize', 2);
  await expect(page.locator('.flash-toast')).toHaveCount(0);

  // The edge is routed once its nodes are measured; wait for it to settle.
  await expect.poll(
    async () => distanceToInput(page, await edgeEnd(page, 'e_1'), 'node_3', 'cells'),
    { message: 'edge e_1 ends at node_3\'s cells handle' },
  ).toBeLessThan(10);

  // Select the node and open the options list of `column`: the Inspector
  // lists `measure`, the upstream wired into the input the parameter reads.
  await page.locator('.svelte-flow__node[data-id="node_3"]').click();
  const block = page.locator('.inspector .param-block')
    .filter({ has: page.locator('.pname', { hasText: 'column' }) });
  await expect(block.getByTestId('options-picker')).toBeVisible();
  await block.getByTestId('options-chevron').click();
  const list = block.getByTestId('options-list');
  await expect(list).toBeVisible();
  await expect(list.getByTestId('options-section-head').locator('.chip')).toHaveText('measure');
  await expect(block.getByTestId('options-item')).toHaveText(CELL_COLUMNS);

  if (CAPTURE_GALLERY) await page.screenshot({ path: path.join(OUT, 'nameless-link-one-input.png') });
});

test('a loaded nameless link into a several-input method is left off the canvas, and a flash names it', async ({ page }) => {
  await openLoadedDocument(page, 'annotate', 1);

  // Only the selector's link is drawn; nothing ends at `annotate`.
  await expect(page.locator('.svelte-flow__edge[data-id="e_0"]')).toHaveCount(1);
  await expect(page.locator('.svelte-flow__edge[data-id="e_1"]')).toHaveCount(0);
  for (const input of ['reference', 'data']) {
    await expect(page.locator(
      `.svelte-flow__node[data-id="node_3"] .svelte-flow__handle.target[data-handleid="${input}"]`,
    )).toBeVisible();
  }

  const flash = page.locator('.flash-toast.flash-error');
  await expect(flash).toHaveText(
    'Left out 1 link that does not name the input it feeds: '
    + 'measure to annotate (imaging.annotate\'s inputs: reference, data). '
    + 'Connect it to the input it should feed.',
  );

  await page.locator('.svelte-flow__node[data-id="node_3"]').click();
  await expect(flash).toBeVisible();
  if (CAPTURE_GALLERY) await page.screenshot({ path: path.join(OUT, 'nameless-link-several-inputs.png') });
});
