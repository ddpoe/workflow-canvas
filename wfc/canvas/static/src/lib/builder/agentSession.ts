/**
 * This browser tab as an agent sees it: the tab's id, its Builder sent to
 * the server, and the draws an agent sends it.
 *
 * Each tab has an id kept in `sessionStorage`. It sends the server its
 * Builder (pipeline, selection and stamp) 300 ms after the last change, and
 * again whenever its event stream (re)connects. It listens on that stream
 * for draws. When one arrives, the tab compares the draw's stamp with its
 * own live stamp at that moment, so an edit inside the push delay still
 * counts as a change, then loads the draw or shows the agent bar as the
 * user's settings say (`agentDraw.ts`), and answers the server with what
 * happened and its Builder after.
 *
 * A draw's load is one undo step (`loadIntoCanvas`), then one more for Tidy
 * when **Tidy after an agent draws** is on. The agent bar is the only
 * question a draw asks: the replace-the-canvas dialog is for the user's own
 * loads.
 */
import { get, writable } from 'svelte/store';
import { nodes, edges, pipelineName, pipelineVariables, selectedNodeId, showFlash } from './stores.js';
import { canvasPipelineId, exportPipeline, loadIntoCanvas, runningOnCanvas, tidyCanvas } from './pipeline.js';
import {
  answerDraw, canvasEventsUrl, fetchAgentSettings, patchAgentSettings, pushCanvasTab,
  type AgentSettings, type AgentSettingsChange, type DrawAnswer, type DrawOutcome, type TabPushResponse,
} from './api.js';
import { builderChanged, builderStamp, decideDraw, keepBuilderPositions, type DrawEvent } from './agentDraw.js';
import { openPipelineInCanvas } from '../history/openPipeline.js';
import { watchPipelineInCanvas } from '../history/watchPipeline.js';
import { fitPipelineRequest, tabRequest, type RunningPipeline } from '../shared/uiState.js';
import type { PipelineJSON } from '../shared/types.js';

/** How long after the last change the tab sends its Builder. */
export const PUSH_DELAY_MS = 300;
/** The `sessionStorage` key of the tab's id. */
export const TAB_ID_KEY = 'wfc.canvas.tabId';
const RECONNECT_FIRST_MS = 2000;
const RECONNECT_MOST_MS = 30_000;

// ---------- The tab's id ----------

/**
 * This tab's id, made on the tab's first call and kept in `sessionStorage`,
 * so a reload keeps it and another tab has its own.
 *
 * Returns:
 *     The id: letters, digits, `-` and `_`, as the server takes.
 */
export function canvasTabId(): string {
  const kept = sessionStorage.getItem(TAB_ID_KEY);
  if (kept) return kept;
  const random = typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`;
  const id = `tab-${random.replace(/[^A-Za-z0-9_-]/g, '')}`.slice(0, 100);
  sessionStorage.setItem(TAB_ID_KEY, id);
  return id;
}

// ---------- The Builder as the tab sends it ----------

/** The selected node ids: the Inspector's node and any Shift-selected ones. */
function currentSelection(): string[] {
  const ids = new Set(get(nodes).filter(n => n.selected).map(n => n.id));
  const one = get(selectedNodeId);
  if (one) ids.add(one);
  return [...ids];
}

/** The Builder now: its document, selection and stamp. */
function builderNow(): { pipeline: PipelineJSON; selection: string[]; stamp: string } {
  const pipeline = exportPipeline();
  return { pipeline, selection: currentSelection(), stamp: builderStamp(pipeline) };
}

/** The last push's answer: whether this tab is the active one, and how many are open. */
export const canvasTabStatus = writable<TabPushResponse | null>(null);

let tabId: string | null = null;
let pushTimer: ReturnType<typeof setTimeout> | null = null;

/** Send the server this tab's Builder now; a failure waits for the next change. */
export async function pushBuilderNow(): Promise<void> {
  if (pushTimer) clearTimeout(pushTimer);
  pushTimer = null;
  if (!tabId) return;
  const { pipeline, selection, stamp } = builderNow();
  try {
    canvasTabStatus.set(await pushCanvasTab(tabId, pipeline, selection, stamp));
  } catch { /* the server is away; the stream's reconnect sends it again */ }
}

function schedulePush(): void {
  if (pushTimer) clearTimeout(pushTimer);
  pushTimer = setTimeout(() => { void pushBuilderNow(); }, PUSH_DELAY_MS);
}

// ---------- The agent bar ----------

/** A draw the agent bar shows, waiting for the user. */
export interface ShownDraw {
  draw: DrawEvent;
  /** The drawn pipeline's name, as the bar shows it. */
  label: string;
  /** Whether Always allow was set when the draw arrived: no overwrite warning. */
  alwaysAllow: boolean;
  /** The user's settings, or null when they could not be read. */
  settings: AgentSettings | null;
  /** Why the settings could not be read, in the server's words. */
  settingsError: string | null;
  /** The canvas's pipeline when it is still running; a load leaves it running. */
  running: RunningPipeline | null;
}

/** The draw the agent bar shows, or null for no bar. */
export const agentDrawBar = writable<ShownDraw | null>(null);

/**
 * Whether the user changed the Builder since the agent read it, now.
 *
 * Args:
 *     draw: The draw, with the stamp the agent read.
 *
 * Returns:
 *     True when the Builder's live stamp differs from the draw's.
 */
export function changedSince(draw: DrawEvent): boolean {
  const { pipeline, stamp } = builderNow();
  return builderChanged(draw.stamp, stamp, pipeline.nodes.length === 0);
}

/** The name the bar shows for a draw: the document's, or the pipeline's id. */
function drawLabel(draw: DrawEvent): string {
  return draw.document?.name || draw.pipelineId || 'an unnamed pipeline';
}

// ---------- Answers ----------

/** Draws this tab answered, by id: sent again when the server re-sends the draw. */
const answered = new Map<string, DrawAnswer>();
/** Draws this tab was sent: a draw sent again is never loaded without asking. */
const seen = new Set<string>();

async function sendAnswer(drawId: string, answer: DrawAnswer): Promise<void> {
  answered.set(drawId, answer);
  try {
    await answerDraw(drawId, answer);
  } catch { /* not held or already answered: the server knows the outcome it can */ }
}

/** Answer `draw` with `outcome` and the Builder as it is now. */
async function answerWithBuilder(draw: DrawEvent, outcome: DrawOutcome, changed: boolean): Promise<void> {
  const { pipeline, selection, stamp } = builderNow();
  await sendAnswer(draw.drawId, { outcome, changed, document: pipeline as unknown as Record<string, unknown>, selection, stamp });
}

// ---------- Loading a draw ----------

/** Where every node on the Builder is now, by id. */
function builderPositions(): Map<string, { x: number; y: number }> {
  return new Map(get(nodes).map(n => [n.id, n.position]));
}

/**
 * Put the draw on the canvas: one undo step for the load, one more for Tidy
 * when it is on. A pipeline-id draw runs History's Open in Canvas, or Watch
 * in Canvas for a pipeline still running.
 *
 * Returns:
 *     Whether the draw is on the canvas.
 */
async function loadDraw(draw: DrawEvent, tidyAfter: boolean): Promise<boolean> {
  const keep = (doc: PipelineJSON) => keepBuilderPositions(doc, builderPositions());
  if (draw.source === 'pipeline' && draw.pipelineId) {
    const label = draw.pipelineId;
    const options = { asked: true, prepare: keep };
    const loaded = draw.running
      ? await watchPipelineInCanvas(draw.pipelineId, label, options)
      : await openPipelineInCanvas(draw.pipelineId, label, options);
    if (!loaded) return false;
  } else if (draw.document) {
    const loading = loadIntoCanvas(keep(draw.document));
    // A drawn document, or a run's lineage, is not yet a submitted pipeline.
    canvasPipelineId.set(null);
    await loading;
    fitPipelineRequest.set(true);
  } else {
    return false;
  }
  if (tidyAfter) tidyCanvas();
  tabRequest.set('builder');
  return true;
}

/**
 * Load the draw the bar shows, as the user chose with Load.
 */
export async function loadShownDraw(): Promise<void> {
  const shown = get(agentDrawBar);
  if (!shown) return;
  agentDrawBar.set(null);
  const changed = changedSince(shown.draw);
  const tidyAfter = shown.settings?.tidy_after_draw ?? true;
  const loaded = await loadDraw(shown.draw, tidyAfter);
  await answerWithBuilder(shown.draw, loaded ? 'loaded_from_bar' : 'dismissed', changed);
}

/** Dismiss the draw the bar shows: nothing loads, and the agent is told. */
export async function dismissShownDraw(): Promise<void> {
  const shown = get(agentDrawBar);
  if (!shown) return;
  agentDrawBar.set(null);
  await answerWithBuilder(shown.draw, 'dismissed', changedSince(shown.draw));
}

/**
 * Set one of the user's agent settings from the bar's checkbox.
 *
 * Args:
 *     change: The setting to set.
 *
 * Returns:
 *     Whether the settings file took it; on a refusal the bar keeps the
 *     setting as it was and a flash gives the server's words.
 */
export async function setAgentSetting(change: AgentSettingsChange): Promise<boolean> {
  try {
    const settings = await patchAgentSettings(change);
    agentDrawBar.update(s => (s ? { ...s, settings, settingsError: null } : s));
    return true;
  } catch (err) {
    showFlash(err instanceof Error ? err.message : String(err), 'error', 6000);
    return false;
  }
}

/**
 * Take a draw the event stream sent.
 *
 * A draw the tab answered before is answered again (the server did not
 * hold the answer); one the bar shows already is left there. A newer draw
 * takes the bar from an older one, which is answered as dismissed: the user
 * can no longer load it. Otherwise the tab compares stamps now and loads
 * the draw or shows the bar, as the settings say.
 *
 * Args:
 *     draw: The draw event.
 */
export async function receiveDraw(draw: DrawEvent): Promise<void> {
  const before = answered.get(draw.drawId);
  if (before) {
    await sendAnswer(draw.drawId, before);
    return;
  }
  const showing = get(agentDrawBar);
  if (showing?.draw.drawId === draw.drawId) return;
  const seenBefore = seen.has(draw.drawId);
  seen.add(draw.drawId);
  // The stamps are compared as the draw arrives, before anything is awaited.
  const changed = changedSince(draw);
  if (showing) {
    agentDrawBar.set(null);
    await answerWithBuilder(showing.draw, 'dismissed', changedSince(showing.draw));
  }
  let settings: AgentSettings | null = null;
  let settingsError: string | null = null;
  try {
    settings = await fetchAgentSettings();
  } catch (err) {
    settingsError = err instanceof Error ? err.message : String(err);
  }
  const decision = decideDraw(changed, settings, seenBefore);
  if (decision.kind === 'load') {
    const loaded = await loadDraw(draw, settings?.tidy_after_draw ?? true);
    await answerWithBuilder(draw, loaded ? decision.outcome : 'dismissed', changed);
    return;
  }
  agentDrawBar.set({
    draw,
    label: drawLabel(draw),
    alwaysAllow: settings?.always_allow ?? false,
    settings,
    settingsError,
    running: runningOnCanvas(),
  });
}

// ---------- The session ----------

/** Draws are taken one at a time, in the order they arrive. */
let drawQueue: Promise<void> = Promise.resolve();

function onStreamMessage(data: string): void {
  let event: { type?: string };
  try { event = JSON.parse(data); } catch { return; }
  if (event.type === 'connected') {
    void pushBuilderNow();
  } else if (event.type === 'draw') {
    drawQueue = drawQueue.then(() => receiveDraw(event as DrawEvent)).catch(() => {});
  }
}

/**
 * Start this tab's session: its id, its pushes and its event stream.
 *
 * The Builder is sent 300 ms after the last change to its nodes, links,
 * name, variables or selection, and again each time the stream connects. A
 * stream the browser gives up on is opened again, waiting longer each time.
 *
 * Returns:
 *     A function that stops the session.
 */
export function startAgentSession(): () => void {
  tabId = canvasTabId();
  const id = tabId;
  let source: EventSource | null = null;
  let retryMs = RECONNECT_FIRST_MS;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;

  const open = () => {
    if (stopped || typeof EventSource === 'undefined') return;
    source = new EventSource(canvasEventsUrl(id));
    source.onopen = () => { retryMs = RECONNECT_FIRST_MS; };
    source.onmessage = (e: MessageEvent) => onStreamMessage(String(e.data));
    source.onerror = () => {
      // The browser reconnects by itself unless it closed the stream.
      if (!source || source.readyState !== EventSource.CLOSED) return;
      source = null;
      retryTimer = setTimeout(open, retryMs);
      retryMs = Math.min(retryMs * 2, RECONNECT_MOST_MS);
    };
  };

  const watched = [nodes, edges, pipelineName, pipelineVariables, selectedNodeId];
  const unsubs = watched.map(s => (s as { subscribe: (fn: () => void) => () => void }).subscribe(schedulePush));
  open();

  return () => {
    stopped = true;
    for (const u of unsubs) u();
    if (retryTimer) clearTimeout(retryTimer);
    if (pushTimer) clearTimeout(pushTimer);
    source?.close();
    tabId = null;
  };
}
