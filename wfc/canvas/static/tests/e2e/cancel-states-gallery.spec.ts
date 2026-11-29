/**
 * A cancelled node in each of its six states, photographed for review:
 * the node on the canvas with its grey cancelled mark, selected, and the
 * Inspector as it opens (Config) with the banner saying why above its
 * tabs and the cancelled square on the Output tab's label. One more
 * picture shows the Output tab of a node that never ran.
 *
 * Each test mocks the status answer with `method_b` cancelled for one
 * reason, runs the pipeline, selects the node and asserts the mark, the
 * banner's whole sentence and the tab's square. Every assertion runs on every run; the PNGs are
 * written only when the gallery is asked for (`CAPTURE_GALLERY`, see
 * playwright.config.ts): `npm run test:e2e:gallery`. They go to
 * `tests/e2e/gallery/cancel-states/`, or to the folder `PW_GALLERY_OUT`
 * names when it is set.
 */
import { expect, test, type Page } from '@playwright/test';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import { CAPTURE_GALLERY } from '../../playwright.config';
import { setupRouteReplay } from '../../src/lib/__fixtures__/route-replay';
import {
  cancelledByUpstreamFailureTimeline,
  nodeState,
  type NodeRunStateInput,
  type Timeline,
  type WorkflowStatusResponse,
} from '../../src/lib/__fixtures__/timelines';

const OUT = process.env.PW_GALLERY_OUT
  ? path.resolve(process.env.PW_GALLERY_OUT)
  : path.join(path.dirname(fileURLToPath(import.meta.url)), 'gallery', 'cancel-states');

/** The status answer's fixed fields, taken from a catalog frame. */
const BASE: WorkflowStatusResponse = cancelledByUpstreamFailureTimeline[0].payload;

/** A two-frame run: both nodes pending, then the final states. */
function timeline(
  overall: string,
  methodA: NodeRunStateInput,
  methodB: NodeRunStateInput,
): Timeline {
  return [
    cancelledByUpstreamFailureTimeline[0],
    {
      delayMs: 120,
      payload: {
        ...BASE,
        overall_status: overall,
        thread_alive: false,
        node_states: { method_a: nodeState(methodA), method_b: nodeState(methodB) },
      },
    },
  ];
}

const A_COMPLETED: NodeRunStateInput = {
  status: 'completed',
  run_ids: ['run-a-1'],
  tally: { running: 0, completed: 1, failed: 0 },
};

interface CancelState {
  /** The PNG's name, without its extension. */
  file: string;
  /** The banner's `data-banner-kind`. */
  kind: string;
  /** The banner's whole text. */
  banner: string;
  timeline: Timeline;
}

const STATES: CancelState[] = [
  {
    file: 'cancel-not-run',
    kind: 'not_run',
    banner: 'Not run: the pipeline ended before it started',
    timeline: timeline('cancelled', A_COMPLETED, { status: 'cancelled', cancel_reason: 'not_run' }),
  },
  {
    file: 'cancel-interrupted',
    kind: 'interrupted',
    banner: 'Interrupted: the server stopped before it started',
    timeline: timeline('cancelled', A_COMPLETED, { status: 'cancelled', cancel_reason: 'interrupted' }),
  },
  {
    file: 'cancel-engine-failed',
    kind: 'engine_failed',
    banner: 'Not run: the engine failed',
    timeline: timeline(
      'failed',
      { status: 'cancelled', cancel_reason: 'engine_failed' },
      { status: 'cancelled', cancel_reason: 'engine_failed' },
    ),
  },
  {
    file: 'cancel-unknown-reason',
    kind: 'unknown',
    banner: 'Cancelled: quota_exceeded',
    timeline: timeline('cancelled', A_COMPLETED, { status: 'cancelled', cancel_reason: 'quota_exceeded' }),
  },
  {
    file: 'cancel-stopped-by-you',
    kind: 'user',
    banner: 'Stopped by you',
    timeline: timeline('cancelled', A_COMPLETED, { status: 'cancelled', cancel_reason: 'user' }),
  },
  {
    file: 'cancel-upstream-failed',
    kind: 'upstream',
    banner: 'Upstream step failed: Method A r_run-a-1',
    timeline: cancelledByUpstreamFailureTimeline,
  },
];

/** The colour the browser resolves a CSS custom property to. */
async function resolvedColour(page: Page, cssVar: string): Promise<string> {
  return page.evaluate((v) => {
    const probe = document.createElement('span');
    probe.style.color = `var(${v})`;
    document.body.appendChild(probe);
    const colour = getComputedStyle(probe).color;
    probe.remove();
    return colour;
  }, cssVar);
}

/**
 * Run the pipeline to `state`'s end, check the node's mark and select the
 * node. The Inspector is left as it opens, on Config.
 */
async function selectCancelledNode(page: Page, state: CancelState): Promise<void> {
  await page.setViewportSize({ width: 1280, height: 720 });
  await setupRouteReplay(page, state.timeline);
  await page.goto('/?fixture=two-methods');
  await page.waitForSelector('.svelte-flow', { timeout: 10_000 });
  await page.locator('.btn-run').click();

  // The node's mark: the square and the word, in the cancelled grey.
  const node = page.locator('[data-id="method_b"]');
  const mark = node.locator('.status-label');
  await expect(mark).toContainText('■', { timeout: 8_000 });
  await expect(mark).toContainText(/cancelled/i);
  await expect(mark).toHaveCSS('color', await resolvedColour(page, '--status-cancelled-ink'));

  await node.click();
  await expect(page.locator('.inspector .tabs .tab.active')).toHaveText('Config');
}

/**
 * The Inspector's banner: the reason's sentence, whole, in view and above
 * the tab strip; and the Output tab's label with the cancelled square.
 */
async function expectReasonAboveTabs(page: Page, state: CancelState): Promise<void> {
  const banner = page.locator('.causality-banner');
  await expect(banner).toHaveCount(1);
  await expect(banner).toHaveAttribute('data-banner-kind', state.kind);
  await expect(banner).toHaveText(state.banner);
  await expect(banner).toBeInViewport({ ratio: 1 });
  const tabs = page.locator('.inspector .tabs');
  const bannerBox = (await banner.boundingBox())!;
  const tabsBox = (await tabs.boundingBox())!;
  expect(bannerBox.y + bannerBox.height).toBeLessThanOrEqual(tabsBox.y);

  const outputTab = tabs.locator('.tab', { hasText: 'Output' });
  await expect(outputTab).toHaveText('Output■ (cancelled)');
  const square = outputTab.locator('[aria-hidden="true"]');
  await expect(square).toHaveText('■');
  await expect(square).toHaveCSS('color', await resolvedColour(page, '--status-cancelled-ink'));
  await expect(square).toBeInViewport({ ratio: 1 });
  await expect(page.getByTestId('node-error-box')).toHaveCount(0);
}

for (const state of STATES) {
  test(`a cancelled node, ${state.kind}: the grey mark, the banner "${state.banner}" above the tabs and the Output tab's square`, async ({ page }) => {
    await selectCancelledNode(page, state);
    await expectReasonAboveTabs(page, state);
    if (state.kind === 'upstream') {
      await expect(page.locator('.causality-banner').getByRole('button', { name: 'r_run-a-1' })).toBeVisible();
    }

    // The run has ended: the toolbar offers Run again, not Stop.
    await expect(page.getByRole('button', { name: /stop/i })).toHaveCount(0);

    if (CAPTURE_GALLERY) await page.screenshot({ path: path.join(OUT, `${state.file}.png`) });
  });
}

test('a node cancelled before it ran, Output open: the reason stays above the tabs and the tab says it did not run', async ({ page }) => {
  const state = STATES[0];
  await selectCancelledNode(page, state);
  await page.locator('.inspector .tabs .tab', { hasText: 'Output' }).click();
  await expect(page.locator('.inspector .tabs .tab.active')).toContainText('Output');
  await expectReasonAboveTabs(page, state);
  await expect(page.locator('.inspector .output-empty')).toHaveText('No output: this node did not run.');
  await expect(page.getByText('Run this pipeline to see output for this node.')).toHaveCount(0);

  if (CAPTURE_GALLERY) await page.screenshot({ path: path.join(OUT, `${state.file}-output-tab.png`) });
});
