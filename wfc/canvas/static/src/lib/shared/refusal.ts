/**
 * Reading the one refusal shape every Canvas API route answers with.
 *
 * A refused request's body is `{kind, message, reasons, hint}` at the top
 * level (a route may add a key of its own beside them, such as the run's
 * `refusals` or a colour check's `check`). `message` is the sentence written
 * for the user, so a caller shows it as it is.
 */

import type { components } from '../types/api.js';

/** The refusal body, as the OpenAPI schema names it (`Refusal`). */
export type RefusalBody = components['schemas']['Refusal'];

/**
 * Whether a parsed response body is a refusal.
 *
 * Args:
 *     body: A parsed JSON body, or anything else.
 *
 * Returns:
 *     True when the body carries a `kind` and a `message` string.
 */
export function isRefusal(body: unknown): body is RefusalBody {
  if (!body || typeof body !== 'object') return false;
  const b = body as Record<string, unknown>;
  return typeof b.kind === 'string' && typeof b.message === 'string';
}

/**
 * The refusal's message, or `undefined` when the body is not a refusal.
 *
 * Args:
 *     body: A parsed JSON body, or anything else.
 *
 * Returns:
 *     The message written for the user.
 */
export function refusalMessage(body: unknown): string | undefined {
  return isRefusal(body) ? body.message : undefined;
}

/**
 * The refusal's message read off a response's raw text.
 *
 * Args:
 *     text: The response body as text.
 *
 * Returns:
 *     The message, or `undefined` when the text is not a refusal body.
 */
export function refusalMessageOfText(text: string): string | undefined {
  try {
    return refusalMessage(JSON.parse(text));
  } catch {
    return undefined;
  }
}
