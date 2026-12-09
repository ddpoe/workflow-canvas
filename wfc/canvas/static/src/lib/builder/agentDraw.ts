/**
 * An agent's draw as a tab decides it: the Builder's stamp, whether the user
 * changed the Builder since the agent read it, whether the bar is asked, and
 * where the drawn nodes go.
 *
 * Everything here is pure: it reads no store and calls no route, so the
 * agent session (`agentSession.ts`) and its tests share one rule.
 */
import { docFingerprint } from './lockFlow.js';
import type { PipelineJSON } from '../shared/types.js';
import type { AgentSettings } from './api.js';

/** The settings a draw reads; the server's `AgentSettings` without its path. */
export type DrawSettings = Omit<AgentSettings, 'path'>;

/** What a draw's event carries, as the canvas's event stream sends it. */
export interface DrawEvent {
  type: 'draw';
  drawId: string;
  tabId: string;
  /** The stamp the agent read, or null for a draw onto an empty Builder. */
  stamp: string | null;
  source: 'document' | 'run' | 'pipeline';
  /** The pipeline to load (document and run sources). */
  document?: PipelineJSON;
  runId?: string | number;
  /** The pipeline to open (pipeline source). */
  pipelineId?: string;
  /** Whether that pipeline is still running (pipeline source). */
  running?: boolean;
}

/** One 53-bit lane of the stamp's hash (cyrb53). */
function hashLane(text: string, seed: number): string {
  let h1 = 0xdeadbeef ^ seed;
  let h2 = 0x41c6ce57 ^ seed;
  for (let i = 0; i < text.length; i++) {
    const ch = text.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 2654435761);
    h2 = Math.imul(h2 ^ ch, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507);
  h1 ^= Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507);
  h2 ^= Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(16).padStart(14, '0');
}

/**
 * The Builder's stamp: its document's fingerprint, positions left out.
 *
 * Two documents that differ only in where their nodes sit have one stamp,
 * so moving nodes is never a change. The fingerprint is the one the lock
 * reads (`docFingerprint`); the stamp is a short hash of it, so the agent
 * reads and sends back a few characters rather than a second copy of the
 * pipeline.
 *
 * Args:
 *     doc: The Builder's document, as `exportPipeline()` writes it.
 *
 * Returns:
 *     The stamp.
 */
export function builderStamp(doc: PipelineJSON): string {
  const fingerprint = docFingerprint(doc);
  return `s${hashLane(fingerprint, 0)}${hashLane(fingerprint, 1)}`;
}

/**
 * Whether the user changed the Builder since the agent read it.
 *
 * Args:
 *     drawStamp: The stamp the agent read, sent with the draw; null when it
 *         sent none, which the server allows only over an empty Builder.
 *     liveStamp: The Builder's stamp now.
 *     builderEmpty: Whether the Builder holds no node now.
 *
 * Returns:
 *     True when the stamps differ, or when a draw with no stamp finds nodes.
 */
export function builderChanged(drawStamp: string | null, liveStamp: string, builderEmpty: boolean): boolean {
  if (drawStamp === null) return !builderEmpty;
  return drawStamp !== liveStamp;
}

/**
 * Whether loading a draw overwrites changes the user has not allowed.
 *
 * The one rule for the overwrite warning: the user changed the Builder
 * since the agent read it, and **Always allow** is off. `decideDraw` asks
 * rather than loads when it holds; the bar shows its warning line while it
 * holds, re-reading `changed` as the user edits.
 *
 * Args:
 *     changed: Whether the user changed the Builder since the agent's read.
 *     alwaysAllow: Whether Always allow is set.
 *
 * Returns:
 *     True when the load would overwrite the user's changes unasked.
 */
export function overwriteWarns(changed: boolean, alwaysAllow: boolean): boolean {
  return changed && !alwaysAllow;
}

/** What the tab does with a draw: load it at once, or show the bar. */
export type DrawDecision =
  | { kind: 'load'; outcome: 'loaded_without_asking' | 'overwrote_always_allow' }
  | { kind: 'ask' };

/**
 * Load a draw at once, or ask with the bar.
 *
 * **Load agent drawings without asking** loads a draw over an unchanged
 * Builder. Over a changed one the bar asks (`overwriteWarns`), unless
 * **Always allow** is set too, when it loads at once. Without the first
 * setting the bar is always shown. Settings that could not be read, and a
 * draw the tab has been sent before (it reached the tab again after a
 * reconnect, past the agent's wait), always ask.
 *
 * Args:
 *     changed: Whether the user changed the Builder since the agent's read.
 *     settings: The user's settings, or null when they could not be read.
 *     seenBefore: Whether this tab was sent this draw before.
 *
 * Returns:
 *     The decision.
 */
export function decideDraw(
  changed: boolean,
  settings: DrawSettings | null,
  seenBefore: boolean,
): DrawDecision {
  if (!settings || seenBefore || !settings.load_without_asking) return { kind: 'ask' };
  if (overwriteWarns(changed, settings.always_allow)) return { kind: 'ask' };
  return { kind: 'load', outcome: changed ? 'overwrote_always_allow' : 'loaded_without_asking' };
}

/**
 * The drawn document with the Builder's position for every node it has.
 *
 * An agent's position applies only to a node the Builder does not hold; a
 * node the Builder holds (by id) stays where the user put it. A new node
 * the agent gave no position is left without one, so the load places it
 * beside the node that feeds it.
 *
 * Args:
 *     doc: The drawn document.
 *     builder: The Builder's node positions, by node id.
 *
 * Returns:
 *     A copy of the document with those positions.
 */
export function keepBuilderPositions(
  doc: PipelineJSON,
  builder: ReadonlyMap<string, { x: number; y: number }>,
): PipelineJSON {
  return {
    ...doc,
    nodes: doc.nodes.map(n => {
      const at = builder.get(n.id);
      return at ? { ...n, position: { x: at.x, y: at.y } } : n;
    }),
  };
}
