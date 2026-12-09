<script lang="ts">
  /**
   * The still-running notice: a load replaced a canvas whose pipeline is
   * still running. The pipeline keeps running; Watch in Canvas puts it back
   * on the canvas live, and Ctrl+Z undoes the load.
   */
  import { stillRunningNotice } from '../shared/uiState.js';
  import { watchPipelineInCanvas } from '../history/watchPipeline.js';

  function watch(): void {
    const running = $stillRunningNotice;
    if (!running) return;
    stillRunningNotice.set(null);
    void watchPipelineInCanvas(running.pipelineId, running.label);
  }
</script>

{#if $stillRunningNotice}
  <div class="still-running" role="status" data-testid="still-running-notice">
    <span class="dot" aria-hidden="true">●</span>
    <span class="text">
      <span class="name">{$stillRunningNotice.label}</span> is still running.
      Watch it in the canvas, or press Ctrl+Z to undo the load.
    </span>
    <button class="btn primary" onclick={watch}>Watch in Canvas</button>
    <button class="btn" title="Dismiss" aria-label="Dismiss" onclick={() => stillRunningNotice.set(null)}>✕</button>
  </div>
{/if}

<style>
  /* Above the flash toast, which sits at the bottom centre. */
  .still-running {
    position: fixed;
    bottom: 76px;
    left: 50%;
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: 10px;
    max-width: 640px;
    padding: 8px 10px 8px 14px;
    background: var(--bg-header);
    border: 1px solid var(--border);
    border-radius: 6px;
    color: var(--text-primary);
    font-size: 13px;
    z-index: 1000;
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.5);
  }
  /* The running dot: run state, so the running colour, with the words. */
  .dot { color: var(--status-active); font-size: 11px; }
  .name { font-family: 'Consolas', 'Courier New', monospace; }
  .btn {
    white-space: nowrap;
    padding: 5px 10px;
    background: var(--bg-header);
    border: 1px solid var(--border);
    border-radius: 3px;
    color: var(--text-secondary);
    font-size: 12px;
    font-family: inherit;
    cursor: pointer;
  }
  .btn:hover { border-color: var(--accent); }
  .btn.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }
</style>
