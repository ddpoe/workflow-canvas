<script lang="ts">
  import { nodes, edges, runState, pipelineName, clearRunState,
           setPipelineError, showFlash, newCanvasGeneration } from './stores.js';
  import { pushState } from './undo.js';
  import { undo, redo } from './undo.js';
  import {
    exportPipeline,
    loadIntoCanvas,
    tidyCanvas,
    confirmReplaceIfDirty,
    canvasPipelineId,
  } from './pipeline.js';
  import { fitPipelineRequest } from '../shared/uiState.js';
  import { dispatchUserStop } from '../machines/root.js';
  import { requestRun, blockedReasons } from './lockFlow.js';
  import { validatePipeline, verdictItems } from '../machines/services.js';
  import ArchiveBadge from './ArchiveBadge.svelte';
  import VersionLabel from '../about/VersionLabel.svelte';
  import { refreshDrafts } from './drafts.js';
  import { clearRefusals, refusalsByNode, showRefusals } from './nodeRefusals.js';
  import { isDraftNode } from './nodeData.js';
  import type { PipelineJSON, CanvasNodeData } from '../shared/types.js';
  import { get } from 'svelte/store';

  // Run-button enabled/disabled flag derived from the bridged
  // `runState.running`, which root.ts updates on each pipelineRunActor
  // snapshot. Double-click protection is structural (the actor's
  // RUN_CLICKED guard); this just keeps the button visually disabled.
  $: runDisabled = $runState.running;
  // Blocked rows in the current lock disable Run; the reasons are its tooltip.
  $: runBlocked = $blockedReasons.length > 0;
  // A canvas holding a draft node runs in draft mode; Run says so.
  $: hasDraft = $nodes.some(n => isDraftNode(n.data as CanvasNodeData));

  export let activeTab: 'builder' | 'registry' | 'history' = 'builder';
  export let onTabChange: ((tab: 'builder' | 'registry' | 'history') => void) | undefined = undefined;

  function doExport() {
    const pipeline = exportPipeline();
    const blob = new Blob([JSON.stringify(pipeline, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${pipeline.name || 'pipeline'}.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function doImport() {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.json';
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file) return;
      const text = await file.text();
      const pipeline: PipelineJSON = JSON.parse(text);
      // The Toolbar JSON upload asks before replacing a canvas with nodes,
      // as the History tab's loads do, and is one undo step. A canvas whose
      // pipeline is still running may be replaced: the notice says so.
      const targetName = pipeline.name || file.name;
      if (!(await confirmReplaceIfDirty(targetName))) return;
      loadIntoCanvas(pipeline);
      // Uploaded JSON is treated as a fresh canvas — the file format
      // (PipelineJSON in shared/types.ts) carries no pipeline_id field,
      // and even when the upload happens to be the same shape as a
      // submitted pipeline.json, the user's "intent" is to load it as
      // unsubmitted (anything else would conflate identity across
      // sessions). Clear the canvas pid.
      canvasPipelineId.set(null);
    };
    input.click();
  }

  async function doValidate() {
    // Every draft node first takes the contract its method.yaml declares
    // now; the server reads each draft again and gives the verdict.
    clearRefusals();
    if (get(nodes).some(n => isDraftNode(n.data as CanvasNodeData))) await refreshDrafts();
    const pipeline = exportPipeline();
    try {
      const result = await validatePipeline(pipeline);
      // A refusal naming a node shows on it and in the Inspector.
      showRefusals(refusalsByNode(result.refusals ?? []));
      if (result.valid) {
        // Clear any stale error banner; confirm via transient toast so the
        // user gets feedback without a blocking modal.
        setPipelineError(null);
        showFlash('Workflow is valid!', 'success');
      } else {
        // One line per refusal, each carrying the node it names: the
        // banner shows that node's label and selects it on a click.
        setPipelineError({
          kind: 'not_found',
          message: 'Validation errors:',
          items: verdictItems(result),
          hint: "Fix each issue in the pipeline, or in the method's files if it says so, then click Validate again.",
        });
      }
    } catch (err) {
      setPipelineError({
        kind: 'unknown',
        message: `Validation request failed: ${String(err)}`,
      });
    }
  }

  function doClear() {
    pushState();
    newCanvasGeneration();
    nodes.set([]);
    edges.set([]);
    clearRunState();
    // Clear the canvas-level pipelineId — a cleared canvas has no
    // submitted-pipeline identity, so a later load names no pipeline as
    // still running until a new submit happens.
    canvasPipelineId.set(null);
  }

  /** Lay out every node by depth, as one undo step, and bring it into view. */
  function doTidy() {
    if (tidyCanvas()) fitPipelineRequest.set(true);
  }

  /**
   * Run goes through the lock flow: with any parameter row still
   * unlocked it opens the lock summary, and the run starts only when the
   * user confirms. It is disabled while the current lock has blocked rows.
   */
  function doRun() {
    requestRun();
  }
</script>

<div class="toolbar">
  <div class="title-wrap">
    <span class="title">Workflow Canvas</span>
    <VersionLabel />
  </div>
  <div class="tabs">
    <button class="tab" class:active={activeTab === 'builder'} onclick={() => onTabChange?.('builder')}>Builder</button>
    <button class="tab" class:active={activeTab === 'registry'} onclick={() => onTabChange?.('registry')}>Registry</button>
    <button class="tab" class:active={activeTab === 'history'} onclick={() => onTabChange?.('history')}>History</button>
  </div>
  <div class="spacer"></div>
  <ArchiveBadge />
  <input class="pipeline-name" type="text" value={$pipelineName}
    oninput={(e: Event) => pipelineName.set((e.target as HTMLInputElement).value)} />
  <div class="actions">
    <button class="btn" onclick={doImport}>Import</button>
    <button class="btn" onclick={doValidate}>Validate</button>
    <button class="btn" onclick={doExport}>Export</button>
    {#if runDisabled}
      <button class="btn btn-stop" onclick={dispatchUserStop}>Stop</button>
    {:else}
      <button class="btn btn-run" onclick={doRun} disabled={runDisabled || runBlocked}
        title={runBlocked ? ['Blocked:', ...$blockedReasons].join('\n') : ''}>&#9654; Run{#if hasDraft} <small class="draft-mode-note">· draft mode</small>{/if}</button>
    {/if}
    <button class="btn btn-muted" onclick={doTidy} disabled={$nodes.length === 0}
      title="Lay out every node in pipeline order (Ctrl+Z undoes it)">Tidy</button>
    <button class="btn btn-muted" onclick={doClear}>Clear</button>
    <button class="btn btn-muted" onclick={undo} title="Undo (Ctrl+Z)">&#8630;</button>
    <button class="btn btn-muted" onclick={redo} title="Redo (Ctrl+Y)">&#8631;</button>
  </div>
</div>

<!-- Status bar -->
{#if $runState.running}
  <div class="status-bar">
    <span>&#9654; Running...</span>
    <span>Nodes: {$nodes.length}</span>
  </div>
{/if}

<style>
  .toolbar {
    display: flex;
    align-items: center;
    padding: 10px 14px;
    background: var(--bg-panel);
    border-bottom: 1px solid var(--border);
    gap: 14px;
    flex-shrink: 0;
  }
  /* The title and the version label beside it; the version menu is placed
     against this box, under the title, from the left. */
  .title-wrap { position: relative; display: flex; align-items: baseline; gap: 8px; flex-shrink: 0; }
  .title { color: var(--text-primary); font-size: 22px; font-weight: 600; white-space: nowrap; }
  .tabs {
    flex-shrink: 0;
    display: flex;
    gap: 2px;
    background: var(--bg-input);
    padding: 4px;
    border-radius: 6px;
  }
  .tab {
    padding: 6px 16px;
    color: var(--text-secondary);
    font-size: 13px;
    background: none;
    border: none;
    border-radius: 4px;
    cursor: pointer;
  }
  .tab.active { background: var(--accent); color: white; }
  .spacer { flex: 1; }
  .pipeline-name {
    background: var(--bg-header);
    padding: 6px 12px;
    border-radius: 4px;
    border: 1px solid var(--border);
    color: var(--text-primary);
    font-size: 13px;
    /* 240px fits most pipeline names beside the version label; the name is
       the one item that gives up width, down to 180px, so no button wraps
       at 1280px. */
    width: 240px;
    min-width: 180px;
    outline: none;
  }
  .actions { display: flex; gap: 8px; align-items: center; flex-shrink: 0; }
  .btn {
    white-space: nowrap;
    padding: 6px 10px;
    background: var(--bg-header);
    border-radius: 4px;
    font-size: 13px;
    color: var(--text-primary);
    border: none;
    cursor: pointer;
  }
  .btn:hover { background: var(--border); }
  .btn-muted:disabled { color: var(--text-muted); cursor: not-allowed; background: var(--bg-header); }
  .btn-run { background: var(--status-ok); color: white; font-weight: 600; padding: 6px 12px; }
  .btn-run:disabled { background: #2e2e32; color: var(--text-muted); cursor: not-allowed; }
  .btn-stop { background: var(--status-failed); color: white; font-weight: 600; }
  .btn-muted { color: var(--text-secondary); }
  /* Below the 1280px layout the items no longer fit on one line (the page
     hides overflow), so the toolbar wraps: the actions move to a second
     row, kept at the right edge, and every button stays on-screen. */
  @media (max-width: 1279.98px) {
    .toolbar { flex-wrap: wrap; row-gap: 8px; }
    .actions { margin-left: auto; }
  }
  .status-bar {
    padding: 5px 14px;
    background: #1e7a3e;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-shrink: 0;
    color: white;
    font-size: 12px;
  }
</style>
