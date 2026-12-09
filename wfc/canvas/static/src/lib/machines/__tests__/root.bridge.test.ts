/**
 * The bridge from the node actors to the canvas nodes' marks
 * (`root.ts::bridgeChildSnapshots`), through the real pipeline machine
 * singleton and the real stores; only `fetch` is stubbed.
 *
 * The bridge writes each node's state when it subscribes, not only on the
 * node's next change: a watched node carries its queued mark from the
 * moment Watch attaches, and a restored node, final before the bridge
 * subscribes, carries its end state at all.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import type { CanvasNodeData, RunStatus } from '../../shared/types';
import { dispatchAttach, dispatchReset, dispatchRestore, pipelineRunActor } from '../root';
import { nodes, runState } from '../../builder/stores';
import type { BackendNodeState } from '../services';
import { NO_REMOTE_PUSH } from '../../__fixtures__/timelines';

function methodNode(id: string) {
  const data = { label: id, method: id, module: 'mod', inputs: [], outputs: [], params: [], paramValues: {}, runStatus: 'idle', expanded: false, nodeType: 'method' } as unknown as CanvasNodeData;
  return { id, type: 'custom', position: { x: 0, y: 0 }, data };
}

const DOC = {
  nodes: [{ id: 'sel', type: 'input_selector' }, { id: 'a', type: 'method' }, { id: 'b', type: 'method' }],
};

/** Each canvas node's mark, by node id. */
function marks(): Record<string, RunStatus | undefined> {
  return Object.fromEntries(get(nodes).map(n => [n.id, n.data.runStatus]));
}

let status: unknown;

beforeEach(() => {
  status = null;
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (String(url).startsWith('/api/workflow/status/') && status) {
      return { ok: true, status: 200, json: async () => status };
    }
    // No answer yet: the poller waits, and the nodes stay as Watch left them.
    return new Promise(() => {});
  }));
  // A watched node that runs opens its log stream: a stream that never
  // sends anything.
  vi.stubGlobal('EventSource', class {
    onmessage = null;
    onerror = null;
    onopen = null;
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });
  nodes.set([methodNode('a'), methodNode('b')] as never);
});

afterEach(async () => {
  dispatchReset();
  await new Promise(r => setTimeout(r, 0));
  vi.unstubAllGlobals();
});

describe('the node marks the bridge writes', () => {
  it('Watch marks every not-started method node queued at once', () => {
    dispatchAttach('pipe-w', DOC);
    expect(marks()).toEqual({ a: 'pending', b: 'pending' });
  });

  it('a watched pipeline ending with a node the record says nothing about leaves it with no mark', async () => {
    const row = (s: Partial<BackendNodeState>) => ({ ...NO_REMOTE_PUSH, ...s });
    status = {
      overall_status: 'completed',
      thread_alive: false,
      node_states: {
        a: row({ status: 'completed', run_ids: ['r-a'], tally: { running: 0, completed: 1, failed: 0 } }),
        b: row({ status: 'no_record' }),
      },
    };
    dispatchAttach('pipe-w', DOC);
    expect(marks().b).toBe('pending');
    await vi.waitFor(() => expect(pipelineRunActor.getSnapshot().value).toBe('done'), { timeout: 3000 });
    expect(marks()).toEqual({ a: 'completed', b: 'idle' });
  });

  it('a restored pipeline shows each node\'s end state, and the toolbar never reads running', () => {
    const seen: boolean[] = [];
    const unsub = runState.subscribe(rs => seen.push(rs.running));
    const row = (s: Partial<BackendNodeState>) => ({ ...NO_REMOTE_PUSH, ...s }) as BackendNodeState;
    dispatchRestore('pipe-r', DOC, {
      a: row({ status: 'failed', run_ids: ['r-a'], error: 'boom' }),
      b: row({ status: 'cleared', cleared_reason: 'results deleted' }),
    });
    unsub();
    expect(pipelineRunActor.getSnapshot().value).toBe('done');
    expect(marks()).toEqual({ a: 'failed', b: 'cleared' });
    // The cleared node's footer hover reads the reason the bridge carries.
    expect(get(nodes).find(n => n.id === 'b')!.data.clearedReason).toBe('results deleted');
    expect(get(nodes).find(n => n.id === 'a')!.data.clearedReason).toBeUndefined();
    expect(get(runState)).toMatchObject({ running: false, jobId: 'pipe-r' });
    expect(seen).not.toContain(true);
  });
});
