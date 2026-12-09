<script lang="ts">
  /**
   * A server refusal's words as the canvas shows them after its node's
   * label: the server's `messageParts`, text as text and every node they
   * name as that node's label on a button that selects it. The words come
   * from the server in parts, so no node id is read out of them or shown.
   * A refusal sent without parts shows its whole message.
   */
  import type { RefusalLine } from '../shared/types.js';
  import { nodes } from './stores.js';
  import { refusalParts, refusedNodeLabel, selectRefusedNode } from './nodeRefusals.js';

  let { line }: { line: RefusalLine } = $props();

  // Each piece as text, or a node and its current label on the canvas.
  let parts = $derived(refusalParts(line).map(p => (p.nodeId
    ? { nodeId: p.nodeId, text: refusedNodeLabel(p.nodeId, $nodes) }
    : { nodeId: null, text: p.text ?? '' })));
</script>

{#each parts as part, i (i)}{#if part.nodeId}<button
      type="button"
      class="refusal-mention"
      data-node-id={part.nodeId}
      title="Select this node"
      onclick={() => selectRefusedNode(part.nodeId!)}
    >{part.text}</button>{:else}{part.text}{/if}{/each}

<style>
  /* Another node the words name: the banner's node chip, smaller. */
  .refusal-mention {
    background: transparent;
    border: 1px solid color-mix(in srgb, var(--status-failed) 40%, transparent);
    border-radius: 3px;
    color: var(--status-failed-ink);
    font: inherit;
    font-weight: 600;
    padding: 0 4px;
    cursor: pointer;
  }
  .refusal-mention:hover {
    background: color-mix(in srgb, var(--status-failed) 15%, transparent);
  }
</style>
