/**
 * The dev toolbar's demo-pipeline fetch reads a failure the one shared way
 * (`shared/fetchJson.ts`): a refused seed run shows the refusal's message as
 * written, keeping its status and body.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchDemoPipeline } from '../devApi';
import { RouteError } from '../../shared/fetchJson';

afterEach(() => vi.unstubAllGlobals());

function answer(status: number, body: string): ReturnType<typeof vi.fn> {
  const fetch = vi.fn(async () => new Response(body, { status }));
  vi.stubGlobal('fetch', fetch);
  return fetch;
}

describe('fetchDemoPipeline', () => {
  it('asks for the topology and returns the pipeline', async () => {
    const fetch = answer(200, JSON.stringify({ nodes: [], edges: [] }));
    await expect(fetchDemoPipeline('fan in')).resolves.toEqual({ nodes: [], edges: [] });
    expect(fetch.mock.calls[0][0]).toBe('/api/dev/demo-pipeline?topology=fan%20in');
  });

  it("a refused seed run reads as the refusal's message, with its status and body", async () => {
    const refusal = { kind: 'refused', message: 'The seed run failed: Docker is not running.', reasons: [], hint: null };
    answer(409, JSON.stringify(refusal));
    const err = await fetchDemoPipeline('reference_root').catch((e: RouteError) => e) as RouteError;
    expect(err).toBeInstanceOf(RouteError);
    expect(err.message).toBe('The seed run failed: Docker is not running.');
    expect(err.status).toBe(409);
    expect(err.body).toEqual(refusal);
  });
});
