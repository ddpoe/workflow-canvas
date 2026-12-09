/**
 * The one way a Canvas API failure reads: a refusal's message as written,
 * anything else as `HTTP <status>: <text>`.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchJson, routeError, RouteError } from '../fetchJson';

afterEach(() => vi.unstubAllGlobals());

function answer(status: number, body: string): void {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(body, { status })));
}

describe('fetchJson', () => {
  it('returns the parsed answer of a 2xx response', async () => {
    answer(200, JSON.stringify({ runs: [1, 2] }));
    await expect(fetchJson('/api/x')).resolves.toEqual({ runs: [1, 2] });
  });

  it('shows a refusal as it was written, keeping its body and status', async () => {
    const refusal = { kind: 'not_found', message: 'No pipeline pipe_1.', reasons: [], hint: '' };
    answer(404, JSON.stringify(refusal));
    const err = await fetchJson('/api/x').catch((e: RouteError) => e) as RouteError;
    expect(err).toBeInstanceOf(RouteError);
    expect(err.message).toBe('No pipeline pipe_1.');
    expect(err.status).toBe(404);
    expect(err.body).toEqual(refusal);
  });

  it('shows any other failure as HTTP <status>: <text>', async () => {
    answer(500, 'boom');
    await expect(fetchJson('/api/x')).rejects.toThrow(/^HTTP 500: boom$/);
  });
});

describe('routeError', () => {
  it('falls back to the status text when the body cannot be read', async () => {
    const resp = { ok: false, status: 502, statusText: 'Bad Gateway' } as unknown as Response;
    expect((await routeError(resp)).message).toBe('HTTP 502: Bad Gateway');
  });

  it('falls back to the status text when the body is empty, never "HTTP 500: " with nothing after it', async () => {
    const resp = new Response('', { status: 500, statusText: 'Internal Server Error' });
    expect((await routeError(resp)).message).toBe('HTTP 500: Internal Server Error');
  });

  it('a whitespace-only body reads as empty too', async () => {
    const resp = new Response('  \n', { status: 503, statusText: 'Service Unavailable' });
    expect((await routeError(resp)).message).toBe('HTTP 503: Service Unavailable');
  });

  it('with no body and no status text, reads HTTP <status> alone', async () => {
    expect((await routeError(new Response('', { status: 500 }))).message).toBe('HTTP 500');
  });
});
