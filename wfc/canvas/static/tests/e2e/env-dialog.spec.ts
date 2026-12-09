/**
 * The Envs dialog in the browser (canvas-ui case 28): register an env from
 * the canvas, as `wfc register-env` does.
 *
 * The env-build routes are served by `fixtures/envBuilds.ts`'s stand-in, the
 * same one `scripts/docs-screenshots.ts` shoots the dialog with; the
 * Registry's lists by a catch-all route, as `registry-module-colour.spec.ts`
 * does. Each source goes through Check (the plan) to a build whose step and
 * log follow it; a failed build shows its message above its log; Cancel
 * ends a running build; and a second build of a name is the server's
 * refusal, which the dialog follows to the running build. The dialog never
 * shows a build's id.
 *
 * Each test leaves a screenshot of the dialog in its `test-results` folder.
 */
import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test';
import { FakeEnvBuilds } from './fixtures/envBuilds';

const json = (body: unknown, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) });

/** Serve the Registry's lists and the env-build routes, and open the env dialog. */
async function openDialog(page: Page, fake: FakeEnvBuilds) {
  await page.route('**/api/**', async (route) => {
    const url = route.request().url();
    if (url.endsWith('/api/registry/modules')) return route.fulfill(json({ modules: [] }));
    if (url.endsWith('/api/registry/methods')) return route.fulfill(json({ methods: [] }));
    if (url.endsWith('/api/registry/samples')) return route.fulfill(json({ samples: [] }));
    if (url.endsWith('/api/registry/envs')) return route.fulfill(json({ envs: [] }));
    return route.fulfill(json({}));
  });
  await fake.install(page);
  await page.goto('/');
  await page.getByRole('button', { name: 'Registry' }).click();
  await page.getByRole('button', { name: /^Envs/ }).click();
  return reopen(page);
}

/** Open the env dialog from the Envs tab. */
async function reopen(page: Page) {
  await page.getByRole('button', { name: '+ Register env' }).click();
  const dialog = page.getByTestId('env-dialog');
  await expect(dialog.getByRole('heading')).toHaveText('Register an env');
  return dialog;
}

async function snap(page: Page, info: TestInfo, name: string): Promise<void> {
  await page.getByTestId('env-dialog').screenshot({ path: info.outputPath(name) });
}

/** The sources, each with its fields filled, what it sends, and how the build names it. */
const SOURCES = [
  { id: 'capture', envName: 'analysis', source: 'conda:analysis',
    fill: async (d: Locator) => {
      await d.getByTestId('env-capture-env').fill('analysis');
    },
    sends: { spec: 'conda:analysis', backend: null, from_path: null, image: null } },
  { id: 'uv', envName: 'aligner', source: 'uv:tools/aligner',
    fill: async (d: Locator) => {
      await d.getByTestId('env-uv-folder').fill('tools/aligner');
      await d.getByTestId('env-uv-groups').fill('plots, gpu');
    },
    sends: { spec: 'uv:tools/aligner', groups: ['plots', 'gpu'] } },
  { id: 'from', envName: 'locked', source: '--from envs/pixi.lock --backend pixi',
    fill: async (d: Locator) => {
      await d.getByTestId('env-from-path').fill('envs/pixi.lock');
    },
    sends: { spec: null, from_path: 'envs/pixi.lock', backend: 'pixi' } },
  { id: 'byo', envName: 'imaged', source: '--image docker://ghcr.io/lab/aligner:1.0',
    fill: async (d: Locator) => {
      await d.getByTestId('env-byo-image').fill('docker://ghcr.io/lab/aligner:1.0');
    },
    sends: { spec: null, backend: 'byo', image: 'docker://ghcr.io/lab/aligner:1.0' } },
] as const;

/** Name the env, Check, and Build once every check passes. */
async function checkAndBuild(dialog: Locator) {
  await dialog.getByTestId('env-check').click();
  await expect(dialog.getByTestId('env-plan')).toContainText('Every check passed. Nothing is written until Build.');
  await dialog.getByTestId('env-build').click();
  await expect(dialog.getByTestId('env-progress')).toBeVisible();
}

test('each source goes through the plan to a build that shows its step and streams its log', async ({ page }, info) => {
  const fake = new FakeEnvBuilds();
  let dialog = await openDialog(page, fake);

  for (const s of SOURCES) {
    await dialog.getByTestId('env-name').fill(s.envName);
    await dialog.getByTestId(`env-source-${s.id}`).click();
    await expect(dialog.getByTestId(`env-source-${s.id}`)).toHaveAttribute('aria-checked', 'true');
    await s.fill(dialog);
    await snap(page, info, `source-${s.id}.png`);

    await dialog.getByTestId('env-check').click();
    const checks = dialog.getByTestId('env-plan-check');
    await expect(checks).toHaveText([
      /The env name/, /The source and its options/, /No env of this name, or Replace is on/,
      /No build of this name is running/, /Docker is ready/]);
    expect(fake.plans.at(-1)).toMatchObject({ name: s.envName, ...s.sends });
    if (s.id === 'capture') await snap(page, info, 'plan.png');

    await dialog.getByTestId('env-build').click();
    const progress = dialog.getByTestId('env-progress');
    await expect(progress).toContainText(`${s.envName} from ${s.source}`);
    await expect(dialog.getByTestId('env-state')).toHaveText(/Building · step 1\/3: FROM mambaorg\/micromamba:1\.5/);
    await expect(dialog.getByTestId('log-pane')).toContainText('#2 [1/3] FROM docker.io/mambaorg/micromamba:1.5');
    expect(fake.starts.at(-1)).toMatchObject({ name: s.envName, token: expect.stringMatching(/^plan-token-/) });

    // The build moves on: its next lines stream in and its step follows.
    fake.log(s.envName, '#5 [2/3] RUN micromamba install -y -n base -f /tmp/env.yaml', 'Transaction: 112 packages');
    fake.step(s.envName, 'step 2/3: RUN micromamba install -y -n base -f /tmp/env.yaml');
    await expect(dialog.getByTestId('log-count')).toHaveText('4 lines');
    await expect(dialog.getByTestId('log-pane')).toContainText('Transaction: 112 packages');
    await expect(dialog.getByTestId('env-state')).toHaveText(/Building · step 2\/3: RUN micromamba install/);
    await expect(dialog.getByTestId('log-note')).toHaveCount(0);
    await expect(dialog).toContainText('Closing leaves the build running.');
    await expect(dialog).not.toContainText(fake.build(s.envName).buildId);
    if (s.id === 'capture') await snap(page, info, 'progress.png');

    // Closing leaves it running; the next source starts from a new dialog.
    await dialog.getByRole('button', { name: 'Close' }).click();
    await expect(dialog).toBeHidden();
    expect(fake.build(s.envName).state).toBe('running');
    dialog = await reopen(page);
  }
});

test('a failed build shows its message above its log', async ({ page }, info) => {
  const fake = new FakeEnvBuilds();
  const dialog = await openDialog(page, fake);
  await dialog.getByTestId('env-name').fill('analysis');
  await dialog.getByTestId('env-capture-env').fill('analysis');
  await checkAndBuild(dialog);

  fake.log('analysis', '#5 [2/3] RUN micromamba install -y -n base -f /tmp/env.yaml',
           'error    libmamba Could not solve for environment specs',
           '    └─ python 9.9** does not exist (perhaps a typo or a missing channel).');
  fake.end('analysis', 'failed', {
    message: 'ERROR: docker build failed (exit 1). Log: .wfc/logs/register-env/analysis.log' });

  const failed = dialog.getByTestId('env-failed');
  await expect(failed).toContainText('The build failed');
  await expect(failed).toContainText('docker build failed (exit 1). Log: .wfc/logs/register-env/analysis.log');
  await expect(failed).not.toContainText('ERROR:');
  await expect(dialog.getByTestId('env-state')).toHaveText(/Failed/);
  await expect(dialog.getByTestId('log-pane')).toContainText('python 9.9** does not exist');
  await expect(dialog.getByTestId('log-count')).toHaveText('5 lines');
  await expect(dialog.getByTestId('env-cancel')).toHaveCount(0);
  await expect(dialog.getByTestId('env-edit')).toHaveText('Change and build again');
  await expect(dialog).not.toContainText(fake.build('analysis').buildId);
  await snap(page, info, 'failed.png');

  // Back to the form as it was.
  await dialog.getByTestId('env-edit').click();
  await expect(dialog.getByTestId('env-name')).toHaveValue('analysis');
  await expect(dialog.getByTestId('env-capture-env')).toHaveValue('analysis');
});

test('Cancel ends a running build, and nothing is recorded', async ({ page }, info) => {
  const fake = new FakeEnvBuilds();
  const dialog = await openDialog(page, fake);
  await dialog.getByTestId('env-name').fill('analysis');
  await dialog.getByTestId('env-capture-env').fill('analysis');
  await checkAndBuild(dialog);
  await expect(dialog.getByTestId('log-count')).toHaveText('2 lines');

  await dialog.getByTestId('env-cancel').click();
  await expect(dialog.getByTestId('env-state')).toHaveText(/Cancelled: nothing recorded/);
  expect(fake.cancels).toEqual([fake.build('analysis').buildId]);
  await expect(dialog.getByTestId('env-cancel')).toHaveCount(0);
  await expect(dialog).not.toContainText('Closing leaves the build running.');
  await expect(dialog.getByTestId('env-edit')).toBeVisible();
  await expect(dialog).not.toContainText(fake.build('analysis').buildId);
  await snap(page, info, 'cancelled.png');
});

test('a second build of a name is refused, and the dialog follows the running one', async ({ page }, info) => {
  const fake = new FakeEnvBuilds();
  const dialog = await openDialog(page, fake);
  await dialog.getByTestId('env-name').fill('analysis');
  await dialog.getByTestId('env-capture-env').fill('analysis');
  await dialog.getByTestId('env-check').click();
  await expect(dialog.getByTestId('env-build')).toBeEnabled();

  // Between the plan and Build, a terminal starts a build of the name.
  fake.startElsewhere('analysis', 'pixi:lab:analysis');
  fake.log('analysis', '#5 [2/3] RUN pixi install --frozen');
  await dialog.getByTestId('env-build').click();
  await expect(dialog.getByTestId('env-refusal')).toContainText(
    "env 'analysis' is already being built");
  await expect(dialog.getByTestId('env-refusal')).toContainText(
    'the build started 2026-12-02T10:00:00+00:00 by wfc register-env, from pixi:lab:analysis');
  await expect(dialog.getByTestId('env-refusal')).toContainText(
    'Wait for it to end, or cancel it where it was started; one env name builds once at a time.');
  await expect(dialog).not.toContainText(fake.build('analysis').buildId);
  expect(fake.starts).toHaveLength(1);
  await snap(page, info, 'refused.png');

  await dialog.getByTestId('env-follow').click();
  const progress = dialog.getByTestId('env-progress');
  await expect(progress).toContainText('pixi:lab:analysis');
  await expect(dialog.getByTestId('log-pane')).toContainText('RUN pixi install --frozen');
  // Another process runs it: no Cancel here, and the dialog says where to cancel.
  await expect(dialog.getByTestId('env-cancel')).toHaveCount(0);
  await expect(progress).toContainText('This build runs in another process');
  await expect(progress).not.toContainText(fake.build('analysis').buildId);
  await snap(page, info, 'followed.png');
});
