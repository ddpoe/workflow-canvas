<script lang="ts">
  /**
   * The agent bar: an agent drew a pipeline into this tab, and the user
   * chooses Load or Dismiss. When the user changed the Builder since the
   * agent read it, the bar warns that loading overwrites those changes and
   * offers Always allow; otherwise it offers Load agent drawings without
   * asking. When the canvas's pipeline is still running, the bar says so:
   * loading leaves it running; Watch in Canvas shows it, and Ctrl+Z undoes the load.
   * The warning follows the Builder while the bar shows.
   */
  import { nodes, edges, pipelineName, pipelineVariables } from './stores.js';
  import {
    agentDrawBar, changedSince, dismissShownDraw, loadShownDraw, setAgentSetting,
  } from './agentSession.js';
  import { overwriteWarns } from './agentDraw.js';

  const changed = $derived.by(() => {
    // Read the stores so the warning follows every edit while the bar shows.
    void [$nodes, $edges, $pipelineName, $pipelineVariables];
    return $agentDrawBar ? changedSince($agentDrawBar.draw) : false;
  });
  const warn = $derived(overwriteWarns(changed, $agentDrawBar?.alwaysAllow ?? false));

  async function toggle(key: 'load_without_asking' | 'always_allow', e: Event): Promise<void> {
    const box = e.currentTarget as HTMLInputElement;
    const wanted = box.checked;
    if (!(await setAgentSetting({ [key]: wanted }))) box.checked = !wanted;
  }
</script>

{#if $agentDrawBar}
  {@const shown = $agentDrawBar}
  <div class="agent-bar" class:warn role="alert" data-testid="agent-draw-bar">
    <div class="lines">
      <div class="line">
        <span class="glyph" aria-hidden="true">✎</span>
        An agent drew a pipeline: <span class="name">{shown.label}</span>
      </div>
      {#if warn}
        <div class="line" data-testid="agent-draw-overwrite">
          <span class="glyph" aria-hidden="true">⚠</span>
          You changed the Builder since the agent read it. Loading the agent's pipeline
          overwrites those changes; Ctrl+Z brings them back.
        </div>
      {/if}
      {#if shown.running}
        <div class="line" data-testid="agent-draw-running">
          <span class="dot" aria-hidden="true">●</span>
          <span class="name">{shown.running.label}</span> is still running. Loading leaves it
          running: Watch in Canvas shows it, and Ctrl+Z undoes the load.
        </div>
      {/if}
      {#if shown.settingsError}
        <div class="line muted">Your agent settings could not be read: {shown.settingsError}</div>
      {/if}
      <label class="setting">
        {#if warn}
          <input type="checkbox" checked={shown.settings?.always_allow ?? false}
                 disabled={!shown.settings} onchange={(e) => toggle('always_allow', e)} />
          Always allow (let the agent overwrite my unsaved changes)
        {:else}
          <input type="checkbox" checked={shown.settings?.load_without_asking ?? false}
                 disabled={!shown.settings} onchange={(e) => toggle('load_without_asking', e)} />
          Load agent drawings without asking
        {/if}
      </label>
    </div>
    <div class="actions">
      <button class="btn primary" onclick={() => void loadShownDraw()}>Load</button>
      <button class="btn" onclick={() => void dismissShownDraw()}>Dismiss</button>
    </div>
  </div>
{/if}

<style>
  /* Under the Toolbar, across the app, so a draw is seen from any view. */
  .agent-bar {
    position: fixed;
    top: 52px;
    left: 50%;
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: 16px;
    max-width: 720px;
    padding: 10px 12px 10px 14px;
    background: var(--bg-header);
    border: 1px solid var(--accent);
    border-radius: 6px;
    color: var(--text-primary);
    font-size: 13px;
    z-index: 1000;
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.5);
  }
  .lines { display: flex; flex-direction: column; gap: 6px; }
  .line { line-height: 1.4; }
  .muted { color: var(--text-secondary); }
  .glyph { display: inline-block; width: 14px; text-align: center; }
  .warn .line[data-testid='agent-draw-overwrite'] { font-weight: 600; }
  /* The running dot: run state, so the running colour, with the words. */
  .dot { color: var(--status-active); font-size: 11px; display: inline-block; width: 14px; text-align: center; }
  .name { font-family: 'Consolas', 'Courier New', monospace; }
  .setting {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--text-secondary);
    font-size: 12px;
    cursor: pointer;
  }
  .actions { display: flex; gap: 8px; }
  .btn {
    white-space: nowrap;
    padding: 5px 12px;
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
