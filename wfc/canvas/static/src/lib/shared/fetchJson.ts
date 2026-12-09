/**
 * One way to call a Canvas API route and read what it answered.
 *
 * Every area's network module (`builder/api.ts`, `history/historyApi.ts`,
 * `registry/api.ts`) reads a failed response here, so a failure reads the
 * same wherever it shows: a refusal's `message` as it was written for the
 * user, and anything else as `HTTP <status>: <body text>` (the status text
 * when the body is empty).
 */
import { refusalMessage } from './refusal.js';

/**
 * A route's non-2xx answer: its status, its parsed body (a refusal when the
 * route refused), and the message to show.
 */
export class RouteError extends Error {
  constructor(message: string, readonly status: number, readonly body: unknown) {
    super(message);
    this.name = 'RouteError';
  }
}

/**
 * A response's body, read once: its text, and the text parsed as JSON.
 *
 * Args:
 *     resp: The response.
 *
 * Returns:
 *     The text (the status text when the body cannot be read or is empty or
 *     only whitespace) and the parsed body, null when the body is empty or
 *     not JSON.
 */
export async function readResponse(resp: Response): Promise<{ text: string; body: unknown }> {
  let raw = '';
  try {
    raw = await resp.text();
  } catch { /* unreadable: the status text stands in */ }
  let body: unknown = null;
  try {
    body = raw.trim() ? JSON.parse(raw) : null;
  } catch { /* not JSON */ }
  const text = raw.trim() ? raw : (resp.statusText ?? '');
  return { text, body };
}

/**
 * The message a failed response shows.
 *
 * Args:
 *     status: The response's status.
 *     text: Its body as text.
 *     body: Its body parsed as JSON, or null.
 *
 * Returns:
 *     The refusal's message when the body is a refusal, else
 *     `HTTP <status>: <text>`, or `HTTP <status>` when there is no text.
 */
export function failureMessage(status: number, text: string, body: unknown): string {
  return refusalMessage(body) ?? (text.trim() ? `HTTP ${status}: ${text}` : `HTTP ${status}`);
}

/**
 * The error a non-2xx response becomes.
 *
 * Args:
 *     resp: The failed response; its body is read.
 *
 * Returns:
 *     A `RouteError` with `failureMessage`'s message.
 */
export async function routeError(resp: Response): Promise<RouteError> {
  const { text, body } = await readResponse(resp);
  return new RouteError(failureMessage(resp.status, text, body), resp.status, body);
}

/**
 * Call a route and parse its JSON answer.
 *
 * Args:
 *     url: The route.
 *     init: The request's method, headers and body, when not a plain GET.
 *
 * Returns:
 *     The parsed answer.
 *
 * Raises:
 *     RouteError: On any non-2xx response.
 */
export async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init);
  if (!resp.ok) throw await routeError(resp);
  return resp.json();
}
