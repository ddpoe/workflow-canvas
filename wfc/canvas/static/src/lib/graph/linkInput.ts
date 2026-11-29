/**
 * A link's two ends as a pipeline document names them, and the input a link
 * feeds: the canvas's reading of both.
 *
 * The Python package `wfc.graph` is the one authority for every graph
 * question; the functions here are the canvas's copies of two of its rules,
 * so a loaded link is drawn where it runs and a link the package refuses is
 * not drawn at all. They are kept in agreement with the package by the shared
 * shape corpus under `tests/shapes/graph/` (the `link-names` and `no-slot`
 * families), which both test runners read.
 *
 * The names: a link names the output it leaves as `source_slot` and the input
 * it feeds as `target_slot`. A document may spell the same two names
 * `sourceHandle` and `targetHandle`. An end given both spellings with
 * different values is refused.
 *
 * The input: a link feeds the input it names. A link that names none feeds
 * its target method's only declared input, and is refused when the method
 * declares several inputs or none.
 */

/** A link as a pipeline document writes it. */
export interface DocumentLink {
  source: string;
  target: string;
  source_slot?: string | null;
  target_slot?: string | null;
  sourceHandle?: string | null;
  targetHandle?: string | null;
}

/** Which end of a link: the output it leaves or the input it feeds. */
export type LinkEnd = 'output' | 'input';

/**
 * The name a link gives one of its ends: `name` (null when it gives none), or
 * `twice` when its two spellings disagree, the slot key's value first.
 */
export type LinkEndName =
  | { name: string | null; twice?: undefined }
  | { name: null; twice: [string, string] };

/**
 * The name `link` gives one of its ends.
 *
 * @param link The link, as the document writes it.
 * @param end The end to read.
 * @returns The slot key's value, else the handle key's; `twice` when both are
 *   present and differ.
 */
export function linkEndName(link: DocumentLink, end: LinkEnd): LinkEndName {
  const slot = (end === 'output' ? link.source_slot : link.target_slot) || null;
  const handle = (end === 'output' ? link.sourceHandle : link.targetHandle) || null;
  if (slot && handle && slot !== handle) return { name: null, twice: [slot, handle] };
  return { name: slot ?? handle };
}

/**
 * The input a link that names none feeds: the method's only declared input.
 * Every declared input counts, required or not.
 */
function onlyDeclaredInput(declaredInputs: readonly string[]): string | null {
  return declaredInputs.length === 1 ? declaredInputs[0] : null;
}

/** Why a link has no input to be drawn at. */
export type InputRefusal = 'several-inputs' | 'no-inputs' | 'input-named-twice';

/** The input a link feeds, or why it is refused. */
export type LinkTargetInput =
  | { input: string; refused?: undefined }
  | { input?: undefined; refused: InputRefusal };

/**
 * The input `link` feeds on its target method.
 *
 * @param link The link, as the document writes it.
 * @param declaredInputs The target method's input names in declared order,
 *   from the contract of the version the node runs.
 * @returns The input's name, or the reason the link is refused.
 */
export function linkTargetInput(
  link: DocumentLink,
  declaredInputs: readonly string[],
): LinkTargetInput {
  const end = linkEndName(link, 'input');
  if (end.twice) return { refused: 'input-named-twice' };
  if (end.name) return { input: end.name };
  const only = onlyDeclaredInput(declaredInputs);
  if (only) return { input: only };
  return { refused: declaredInputs.length === 0 ? 'no-inputs' : 'several-inputs' };
}

/** A link a load left off the canvas, in the words its notice uses. */
export interface LeftOutLink {
  /** The source node, as the canvas labels it. */
  source: string;
  /** The target node, as the canvas labels it. */
  target: string;
  why: InputRefusal | 'output-named-twice';
  /** The target method (`module.method`), for a link that names no input. */
  method?: string;
  /** The target method's declared inputs, for a link that names no input. */
  inputs?: readonly string[];
  /** The two names an end is given, for a link that names an end twice. */
  names?: [string, string];
}

/** One sentence (or two) about the links left out for one kind of reason. */
function sentence(
  links: LeftOutLink[],
  one: string,
  many: string,
  clause: (link: LeftOutLink) => string,
  closing: [string, string] | null,
): string {
  if (links.length === 0) return '';
  const single = links.length === 1;
  const head = single ? `Left out 1 link that ${one}` : `Left out ${links.length} links that ${many}`;
  const tail = closing ? ` ${single ? closing[0] : closing[1]}` : '';
  return `${head}: ${links.map(clause).join('; ')}.${tail}`;
}

/**
 * The notice for the links a load left off the canvas.
 *
 * @param leftOut The links left out, in document order.
 * @returns The notice's text; empty when no link was left out.
 */
export function leftOutNotice(leftOut: readonly LeftOutLink[]): string {
  const nameless = leftOut.filter(l => l.why === 'several-inputs' || l.why === 'no-inputs');
  const inputTwice = leftOut.filter(l => l.why === 'input-named-twice');
  const outputTwice = leftOut.filter(l => l.why === 'output-named-twice');
  const pair = (l: LeftOutLink) => `${l.source} to ${l.target}`;
  const twice = (l: LeftOutLink) => `${pair(l)} ('${l.names?.[0]}' and '${l.names?.[1]}')`;
  const toInput: [string, string] = [
    'Connect it to the input it should feed.',
    'Connect each to the input it should feed.',
  ];
  return [
    sentence(
      nameless,
      'does not name the input it feeds',
      'do not name the input they feed',
      l => (l.why === 'no-inputs'
        ? `${pair(l)} (${l.method} declares no inputs)`
        : `${pair(l)} (${l.method}'s inputs: ${(l.inputs ?? []).join(', ')})`),
      // A method that declares no inputs has none to connect the link to.
      nameless.some(l => l.why === 'several-inputs') ? toInput : null,
    ),
    sentence(
      inputTwice,
      'names its input twice and differently',
      'name their input twice and differently',
      twice,
      toInput,
    ),
    sentence(
      outputTwice,
      'names its output twice and differently',
      'name their output twice and differently',
      twice,
      ['Connect it from the output it should leave.', 'Connect each from the output it should leave.'],
    ),
  ].filter(Boolean).join(' ');
}
