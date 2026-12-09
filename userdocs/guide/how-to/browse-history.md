<!-- generated from pm_mvp::docs/consumer/how-to/browse-history @ 37f56ef7e491; do not edit -->

# Browse Past Runs in History

## The History Tab

The History tab shows the project's past runs, including runs started with `wfc run-pipeline`. A summary line counts the runs by status.

Click any run to open it in the run detail panel; [Look at a Run's Results](run-details.md) covers what the panel shows.

**Views.** Switch between three views at the top:

- **Descendants** (the default): for each sample, a tree of the runs that executed. See [The Descendants View](#the-descendants-view).
- **Lineages**: one row for each chain of runs, from the sample to the last step. See [The Lineages View](#the-lineages-view).
- **Pipelines**: one row for each pipeline you ran. See [The Pipelines View](#the-pipelines-view).

**Filters.** The filter bar applies to every view. Narrow the runs by time range (last 24 hours, 7 days or 30 days), module, methods, samples, status and free-text search. The buttons at the end of the bar show only favorites (★), show or hide archived runs (archived runs are hidden by default), turn on select mode for export, refresh, and reset the filters.


## What Is on a Run Card

Each card in the Descendants view is one run: one step of a pipeline on one sample.

:::{figure} ../_images/history-card-parts.png
:alt: A run card from History's Descendants view with its parts labelled: the status dot, the method name __demo__label, the NAME pill reading v1, the METHOD pill reading v1, the coloured bar on its left edge, and the line saying how long ago it started and how long it took

A run card of the demo's `label` step, after the first run.
:::

- **Status**: the dot before the method name. It is green when the run succeeded, amber while it runs, red when it failed, and grey when it was cancelled or is waiting to start.
- **Method**: the method the step ran.
- **Favorite**: click ☆ to mark the run as a favorite (★); the ★ button in the filter bar then shows only favorites.
- **Name** (`NAME`): `v1` for the first run of this method on this sample, `v2` for the second, and so on, counting runs reused from the cache. **Rename** in the run detail panel gives the run a name of your own, which shows here instead.
- **Version** (`METHOD`): the version of the method the run used.
- **When and how long**: how long ago the run started and how long it took, for example `34m ago · 3.7s`.
- **Module colour**: the bar on the card's left edge and the tint of the card are the colour of the method's module, as on its node in the Builder.

A card's border is coloured only when the run needs attention: amber while it is queued or running, red when it failed, grey when it was cancelled.

- A failed run's card reads **✗ Failed** with how long it ran. Click **✗ Failed** to open the run on its **Output** tab, where its log shows what went wrong.
- A cancelled run's card says why it was cancelled, for example `cancelled — Stopped by you` or `cancelled — Upstream step failed`.
- A run that used the outputs of several earlier runs carries an `N parents` pill, and appears under each of them.
- In select mode, a checkbox on each card picks the run for export.

A draft's steps are shown with their own cards; see [Draft in the Canvas](draft-in-the-canvas.md#look-at-the-results).

The Lineages view's cards are shorter: they show the status, method, favorite star, name and sample, and a `⟳ CACHED` pill on a run reused from the cache.


## The Descendants View

The Descendants view shows what ran, sample by sample. Each sample's name heads a tree of run cards. A run whose input was the sample itself sits at the top of the tree, and each later run sits under the run whose output it used, joined to it by an arrow. A filter that hides a run's parents moves the run up the tree.

:::{figure} ../_images/history-descendants.png
:alt: History's Descendants view after the demo's first run, with labels: the heading ctrl_01 is marked as the sample, the preprocess card under it as a run, the filter_cells card under it as a run that used the output of the run above it (the arrow to its left joins them), and the treat_01 heading below as the next sample's tree

The Descendants view after the demo's first run, labelled.
:::

- Samples are listed by name. Under a run, the runs it fed are listed by method.
- Click ▼ beside a card to fold the runs under it, and ▶ to show them again. **Collapse all** and **Expand all** sit at the end of the filter bar.
- Runs served from the cache are left out, so after a re-run the tree shows only new work. A run that executed after a reused step sits under the earlier run whose results it reused.
- **−**, **+** and **Fit** in the lower right zoom the cards; Ctrl+wheel, the `+` and `-` keys, and `0` for Fit do the same. Fit, the setting on a first visit, enlarges the cards, by up to half again, to fill the view's width. Your choice is kept for the next visit.

**Focus on one run.** Open a run and click **→ Descendants** in its detail panel to show only that run and the runs downstream of it; a banner names the run. **Show all runs** returns to the full view.


## The Lineages View

The Lineages view shows how each result was made: one row for every run that no other run used, with every run before it, from left to right in the order they ran. Each row is headed by its number and its sample. A run that fed two later steps appears in the row of each, so after the demo's first run each sample has two rows, one ending at `plot` and one at `summarize`.

Runs served from the cache carry a `⟳ CACHED` pill, so a re-run gets its own row even when every step in it was reused. Rows are listed newest first.

After a pipeline's first run, every step in the Lineages view has executed:

![The Lineages view after a first run: horizontal lineage chains, every step freshly executed](../_images/history-lineages-first-run.png)

Change one parameter on the last step and run again, and only that step executes. Its new row shows the reused upstream steps marked `⟳ CACHED`, followed by the new run:

![The Lineages view after re-running with a changed plot parameter: cached upstream steps are marked CACHED and feed the freshly executed plot](../_images/history-lineages-cached.png)

When a filter hides a run, its row joins the runs on either side of it.


## The Pipelines View

The Pipelines view has one row for each pipeline you ran, newest first.

![The Pipelines view: one row per pipeline under column headers, with its status, runs bar and counts, and one pipeline expanded to list its runs by step](../_images/history-pipelines.png)

Each row shows:

- **Status**: SUCCEEDED, FAILED, CANCELLED, RUNNING, or MIXED when some of its runs succeeded and others failed or were cancelled.
- **Pipeline**: the name the pipeline had when you ran it, or the start of its ID when it had none.
- **Runs**: a small bar and the runs counted in words, for example `4 ran · 3 cached · 1 failed · 2 pending`: *ran* runs succeeded by running, *cached* reused an earlier result, and *pending* are runs the pipeline will still make.
- **Samples**: how many samples it ran on.
- **Started**: how long ago it started; hover for the date and time.
- **Actions**: **Open in Canvas ↗** loads the pipeline onto the canvas with its last run's statuses; the **⋯** menu also downloads its pipeline JSON and copies its ID. While a pipeline is running, its row offers **Watch in Canvas ↗**, which shows it running on the canvas, and **Stop**.

Click a row to list its runs, step by step and then by sample. Each run shows its status, the step, the method version it used (a green dot marks the method's newest version), the sample, the run's name, how long it took, and its run ID. Hover over a CANCELLED run to see why. Click a run to open it.


## From History Back to the Builder

Three actions load History into the Builder:

- **Open in Canvas ↗** on a row of the Pipelines view loads the pipeline as it was submitted, including its pipeline variables and bindings, and shows how each step's last run ended, live if it is still running.
- **Open lineage in Canvas** in the detail panel rebuilds the run and every run upstream of it as a pipeline, each connection using the output and input slot the run actually used. Each node is pinned to the version that run used. Run it as-is to reuse its results, or change a parameter and run it as a new pipeline.
- **Reference in Canvas** in the detail panel adds a Run Reference node for the run to the current canvas and keeps everything already there, so a new pipeline can use its outputs as input. A message with **Jump to node** shows where it landed.

To keep the exact pipeline a run used, open the **⋯** menu on its row in the Pipelines view and choose **Download pipeline JSON**. The file has every method node pinned to the version it ran, so loading it later runs the same versions.

Both Open actions replace the canvas.
