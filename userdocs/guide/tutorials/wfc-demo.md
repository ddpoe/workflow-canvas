<!-- generated from pm_mvp::docs/consumer/tutorials/wfc-demo @ f124450aad48; do not edit -->

# A Tour of the Demo

## The Analysis

This page shows Workflow Canvas working on one small analysis, from the data going in to the figures coming out. Each section ends by pointing to the page that covers its topic in full.

An experiment produced three samples of cells, one control and two treated.

:::{admonition} The question
:class: wfc-question

Does the treatment raise the cells' intensity? Or: do we see more cells above the cutoff in either treated sample than in the control?
:::

**The samples.** Each sample is one CSV file of 400 cells. Each row is one cell, and each column is a feature measured for that cell: its `intensity`, its `area` and a `quality` score. In two rows of every file the intensity is missing; the first step removes those rows.

:::{figure} ../_images/demo-intensity-distributions.svg
:alt: Three density curves of cell intensity stacked on one axis. The control sample ctrl_01 has one peak around 105. In treat_01 about two thirds of the cells sit around 190, and in treat_02 most sit around 240. A dashed line marks the cutoff at 150.
:class: dark-light

The intensity of the cells in each sample. The treated samples look brighter than the control. The pipeline counts how many cells in each are above the cutoff.
:::

**The steps.** Every sample goes through the same five scripts. The last two both read what `label` wrote:

```{mermaid}
flowchart LR
    preprocess --> filter_cells --> label
    label --> summarize
    label --> plot
```

| Step | What it does |
|---|---|
| **preprocess** | drops the cells with no `intensity` value |
| **filter_cells** | keeps the cells with `quality` at or above `min_quality` (0.5) |
| **label** | adds a `label` column: `above` or `below`, depending on whether `intensity` reaches `threshold` (150) |
| **summarize** | reports the cell count and mean intensity for each label |
| **plot** | draws the sample's intensity distribution: a smooth density curve over a faint histogram, shaded blue below the threshold and green above it, for intensity |

By hand, that is five scripts run three times each, in the right order, with the same settings every time, and a note somewhere of which settings made which figure. In this demo wfc does it: the five scripts are the steps of one pipeline, the three samples go in at one end, and every one of the 15 runs is recorded with the code, the settings and the software that produced it. Follow this demo to see how wfc answers this question, and how it would answer yours.


## Start the Demo

`wfc demo` puts that analysis into a project and opens it in the Canvas, so you can see each part of wfc on a real pipeline before you bring in your own scripts.

You need wfc installed, with Docker running and git: see [Install Workflow Canvas](../install.md).

```bash
wfc init --dir demo_project   # makes the demo_project folder and sets up a wfc project in it
cd demo_project               # moves into that folder
wfc doctor                    # checks that git, Docker and the archive are ready
wfc demo                      # adds the demo pipeline and opens it in the Canvas
```

When `wfc init` asks where to keep the archive, press Enter to use the suggested folder. Every line `wfc doctor` prints should say `OK`; a line that doesn't says how to fix it.

`wfc demo` then does four things and opens the Canvas in your browser:

::::{div} wfc-steps

1. **A pinned environment**

   It packs the software the steps run with into a container, pins it to one exact build and remembers it, so the steps run the same on any computer ([The Tools Behind Workflow Canvas](../explanation/how-the-pieces-fit-together.md#docker-the-software-and-dependencies)). The first time, this takes a few minutes.

2. **The scripts**

   It hands wfc the five scripts. wfc keeps its own copy of each, so it knows exactly which version of a script produced a result.

3. **The samples**

   It registers the three CSV files, so wfc knows what went in.

4. **The pipeline**

   It wires the five scripts into one pipeline, ready to run.

::::

These are the same four things you do with your own analysis; the demo does them for you. [Build Your Own Pipeline](../how-to/build-your-own-pipeline.md) lists them as steps.

The Canvas stays open until you press Ctrl+C in the terminal.

:::{warning}
Keep the demo in one project. Running `wfc demo` in a second project on the same computer rebuilds the demo's software, and the first project's demo can then stop running ([Known Issues](../reference/known-issues.md#two-projects-that-register-an-environment-under-the-same-name-lose-each-others-image)).
:::

The demo has launched. The next section goes over what you see.


## The Builder: Run the Pipeline

When the demo launches, this is what you see: the **Builder**, the tab where you put a pipeline together and run it. This section names its parts, shows where the three samples and the five steps are, then runs the analysis. Try each thing as you read: reloading the page puts the demo pipeline back as `wfc demo` wrote it.

On screen, every name the demo registered starts with `__demo__`, such as `__demo__label`. This page leaves the prefix off.

### The Four Parts

The Builder has four parts.

:::{figure} ../_images/builder-four-parts.png
:alt: The Builder with the demo pipeline loaded and its four parts outlined and numbered: 1 Method list on the left, 2 Canvas in the middle, 3 Inspector on the right, 4 Runs Preview along the bottom

The four parts of the Builder, with the demo pipeline loaded.
:::

::::{div} wfc-steps

1. **Method list**

   On the left: what you can put on the canvas. Every registered method is listed here under its module.
2. **Canvas**

   In the middle: the pipeline. Each box is a node, and each line carries one node's output to the next node's input, from left to right.
3. **Inspector**

   On the right: the details of the node you clicked. In the picture it shows `label`.
4. **Runs Preview**

   Along the bottom: every run the pipeline will start. The demo has five steps and three samples, so it lists 15 runs. Close it with × to give the canvas more room, and open it again from the **Runs Preview** tab at the bottom edge.

::::

The canvas holds the analysis from the top of this page. The node on the far left, the Input Selector, feeds the three samples in, and the five boxes after it are the five steps, wired left to right as in the diagram.

[Wire a Pipeline](../how-to/wire-a-pipeline.md) goes through each part in full: the method list, the Input Selector that feeds the samples in, what a node shows, and choosing a method's version.

### Run the Analysis

Now run the analysis from the top of this page: the five steps, on all three samples.

:::::{div} wfc-steps

1. **Look at a step**

   Click the `label` node. The Inspector opens it and lists its parameters, the settings the script reads when it runs. `label` has two: `threshold`, the intensity cutoff, set to 150, and `label_column`, the name of the column it adds. [Set Parameters](../how-to/set-parameters.md) covers editing them.

2. **Run it**

   Press **Run** in the toolbar. It runs all five steps for all three samples.

   <video controls playsinline preload="metadata" style="display:block;width:100%;max-width:860px;margin:1rem auto;"><source src="../videos/builder-run.webm" type="video/webm"></video>

   While the pipeline runs, each node's status line changes: queued, then running, then completed. The steps run in order, because each one needs the output of the step before it. The first run takes a minute or two; the video shows the wait sped up. [Check and Run a Pipeline](../how-to/check-and-run.md) covers checking a pipeline before you run it and following it while it runs.

   Click a node while it runs and open the Inspector's **Output** tab: the step's script prints what it read, what it dropped and what it wrote.

3. **Run it again**

   Press **Run** again without changing anything. No step runs: each node reads **completed** with a **cached** pill.

   :::{figure} ../_images/builder-rerun-cached.png
   :alt: The Builder after a second run with nothing changed: all five nodes read completed with a cached pill, and the Inspector's Output tab for label says Cache hit, outputs reused

   A second run with nothing changed: every step is reused from the first run.
   :::

   wfc reuses a step's result when its script, its environment, its inputs and its parameters are the same as in an earlier run.

4. **Change one thing and run once more**

   Click `label`, set `threshold` to 120, press Enter, and press **Run**. If another row on the node is still unlocked, Run first lists it: click **Lock and run**.

   :::{figure} ../_images/builder-rerun-changed.png
   :alt: The canvas after threshold was changed and the pipeline run again: preprocess and filter_cells read completed with a cached pill, while label, summarize and plot read completed without one

   After changing `threshold`: the first two steps are reused, and `label` and the steps after it ran again.
   :::

   The first two steps, `preprocess` and `filter_cells`, are cached again, because nothing about them changed. The third, `label`, ran again with the new threshold, and `summarize` and `plot` ran again because the file they read changed. [Caching & Reproducibility](../explanation/caching-and-reproducibility.md) explains what decides whether a step is reused.

:::::


## The Registry: Look at the Scripts

The **Registry** tab lists everything registered in the project, on four sub-tabs: **Modules**, **Methods**, **Envs** and **Samples**. For the demo that is three modules, five methods, one environment and three samples. On **Methods**, click a method to see its inputs, outputs and parameters beside its script, and click a parameter to see its description.

:::{figure} ../_images/registry-methods.png
:alt: The Registry's Methods sub-tab with the demo's preprocess method open: its input and output on the left, its two parameters, drop_na and value_column, opened to show each one's type, default, description and whether it is required, and its script on the right

The Registry's **Methods** sub-tab, with the demo's `preprocess` method open and its two parameters opened: each shows its type, its default and its description.
:::

Each demo script has comments that match its code to its inputs, parameters and outputs, so you can use one as a starting point for your own methods; see [Write a Method in Python](authoring-a-method-script.md).

A pipeline can only use what is registered here. To register your own:

- [Register a Module](../how-to/register-a-module.md)
- [Write a Method](../how-to/write-a-method.md)
- [Register an Environment](registering-an-environment.md)
- [Register Samples](../how-to/register-samples.md)

[Browse and Register in the Registry](../how-to/browse-the-registry.md) covers the tab itself.


## History: Inspect the Runs

The **History** tab lists the project's runs. It opens on the **Descendants** view: one tree per sample, with a card for each run that executed, each step under the step that fed it. After the demo's first run that is five cards per sample.

:::{figure} ../_images/history-descendants.png
:alt: History's Descendants view after the demo's first run, with labels: the heading ctrl_01 is marked as the sample, the preprocess card under it as a run, the filter_cells card under it as a run that used the output of the run above it (the arrow to its left joins them), and the treat_01 heading below as the next sample's tree

The Descendants view after the demo's first run. Each sample heads a tree; each card is one run, one step on that sample, under the run whose output it used.
:::

Steps that were reused from the cache are left out of this view; the **Lineages** view shows them. [Browse Past Runs in History](../how-to/browse-history.md) covers what is on a run card, the three views and the filters.

The runs hold the answer to the question this page started with: do we see more cells above the cutoff in either treated sample than in the control?

::::::{div} wfc-steps

1. **Read the counts**

   Click a `summarize` card to open that run's detail panel. Its **Artifacts** tab lists `summary.csv`; click the file's name to open it in the viewer, which shows it as a table: how many cells were labelled `above` and `below` the cutoff, and their mean intensity. With the demo's default parameters, the three samples give:

   | Sample | Above the cutoff | Below | Share above |
   |---|---|---|---|
   | `ctrl_01`, control | 5 | 367 | 1% |
   | `treat_01`, treated | 211 | 152 | 58% |
   | `treat_02`, treated | 259 | 43 | 86% |

   :::{admonition} The answer
   :class: wfc-answer

   Yes. Both treated samples have far more cells above the cutoff than the control: about one cell in a hundred in the control, more than half in `treat_01`, and most in `treat_02`.
   :::

   The counts come to fewer than 400 because the first two steps removed the cells with no intensity or with low quality.

2. **See it in the figure**

   Click a `plot` card. Its **Artifacts** tab lists the figure under its image heading, with its preview closed: click the arrow beside it to show the preview in the panel. Click the file's name to open it in the viewer, where you can zoom in and move around the plot. The cells below the cutoff are shaded blue and the cells above it green. The download icon beside each file saves it. If the panel feels narrow, drag its left edge to widen it.

   ::::{div} wfc-gallery

   :::{figure} ../_images/run-detail-panel.png
   :alt: A completed plot run's detail panel on the Artifacts tab, with the figure's preview open

   A `plot` run's Artifacts tab, with the figure's preview open in the panel.
   :::

   :::{figure} ../_images/run-detail-viewer.png
   :alt: treat_02's figure open in the viewer: a density curve over a faint histogram, blue below the threshold and green above it

   The same figure opened in the viewer, where you can zoom in and move around.
   :::

   ::::

   [Look at a Run's Results](../how-to/run-details.md) covers everything the run detail panel shows.

3. **See what produced it**

   On the run's **Overview** tab, open the **Cache-key inputs** card at the bottom. It lists what wfc compared to decide whether it could reuse the run: the method's code, its environment, its inputs and its params. Change one of the `plot` step's params, run the pipeline again and open the new `plot` run: in the cache key, only its `params` hash differs from the earlier run's, which is why that step ran again while the steps above it were reused.

   :::{figure} ../_images/run-detail-cache-key-inputs.png
   :alt: The Cache-key inputs card of a demo plot run, with its method, env, slots table and params table

   The Cache-key inputs card: what wfc compared to decide whether to reuse the run.
   :::

::::::

To copy any step's output out of wfc, use the run ID shown in the detail panel:

```bash
wfc export --run <run-id>                                  # list the run's outputs
wfc export --run <run-id> --slot <output-name> --dest <dest>   # copy one output to <dest>
```


## Change the Parameters and See What Moves

With the default parameters, almost every control cell is labelled `below` and most treated cells `above`. Change a parameter, run again, and look at the new result in History.

:::::{div} wfc-steps

1. **Change a number**

   In the Builder, click `label`, set `threshold` to 200, press Enter, and press **Run**. If another row on the node is still unlocked, Run first lists it: click **Lock and run**.

   When the run ends, open **History**. Under `ctrl_01`, click the `summarize` card with the newest time, and open `summary.csv` from its **Artifacts** tab.

   :::{figure} ../_images/demo-threshold-200-summary.png
   :alt: The summary.csv of ctrl_01's summarize run open in the viewer as a table with one row: label below, n_cells 372, mean_intensity 104.37

   The control's `summary.csv` with `threshold` at 200: one row, because every cell is now `below`.
   :::

   No control cell reaches 200, so the control has no `above` row at all. The treated samples still have cells above the cutoff, but fewer than at 150:

   | Sample | Above 200 | Below | Share above | Share above at 150 |
   |---|---|---|---|---|
   | `ctrl_01`, control | 0 | 372 | 0% | 1% |
   | `treat_01`, treated | 69 | 294 | 19% | 58% |
   | `treat_02`, treated | 243 | 59 | 80% | 86% |

2. **Pick a different column**

   The `plot` step draws the column named in its `value_column` parameter. Go back to the Builder, click `plot`, and click the arrow in the `value_column` row.

   :::{figure} ../_images/demo-plot-column-picker.png
   :alt: The Inspector on plot with the value_column list open: the options of label, with id, intensity (ticked), area and quality under Fixed, and label under Built from label_column

   The `value_column` list on `plot`: the columns of the table coming in from `label`.
   :::

   The list holds the names of the columns in the table `plot` reads. They come from the `label` step, whose method declares which columns its output has. [Pick a Column](../how-to/set-parameters.md#pick-a-column) covers using such a list, and [Offer Names to Pick From](../how-to/pick-columns-in-the-canvas.md) covers declaring the names in a method of your own.

   Click `area`, press Enter to lock the row, and press **Run**. In History, click the newest `plot` card under `treat_02` and open the figure's preview on its **Artifacts** tab.

   :::{figure} ../_images/demo-plot-area-panel.png
   :alt: The detail panel of treat_02's newest plot run on the Artifacts tab, with the figure's preview open: one wide peak of cell area around 250, with the blue and green bars stacked

   The same sample, `treat_02`, drawn by `area` instead of `intensity`.
   :::

   Compare it with the `treat_02` figure in the History section above. By intensity, the cells labelled `above` sit to the right of the cells labelled `below`. By area they form one peak, where the `below` bars (blue) and the `above` bars (green) stack on each other: the two groups differ in intensity but not in area. The legend counts 59 and 243 cells because `threshold` is still 200. `label` splits the cells by intensity, so with another column the figure draws no dashed line and no shading: the bars show which side each cell is on.

3. **See what ran again**

   After each run, the nodes in the Builder say which steps ran and which were reused:

   | Change | Ran again | Reused (**cached**) |
   |---|---|---|
   | `threshold` on `label` | `label`, `summarize`, `plot` | `preprocess`, `filter_cells` |
   | `value_column` on `plot` | `plot` | `preprocess`, `filter_cells`, `label`, `summarize` |

   A step runs again when its own parameters changed or when a step before it produced a new file. Every other step is reused from an earlier run. [Caching & Reproducibility](../explanation/caching-and-reproducibility.md) explains what decides it.

:::::

More to try: change `min_quality` on `filter_cells`, and the cell count of `treat_02`, which has the most low-quality cells, changes the most. Raise `smoothing` on `plot` to 2 for a smoother curve, or change `bins` for the number of bars.


## Export a run and rerun it

Any run can leave wfc as one zip that holds everything that made it: the samples it read, each step's code, parameters and container image, and how each step was launched. Whoever receives it reruns it with Python and Docker, without installing wfc, and sees for each output whether it came out the same.

::::{div} wfc-steps

1. **Export a `plot` run.** In the History tab, open the `plot` run for `ctrl_01` and click **Export run** in the detail panel's header. Turn on **Include outputs** and **Include images**, then click **Export**. The dialog shows that the bundle holds four steps: `plot` and the three steps above it. From the command line, take the run ID from the detail panel, or find it with `wfc runs --method __demo__plotting.__demo__plot`:

   ```bash
   wfc export-run --run <run-id> --out demo-plot.zip --with-outputs --with-image
   ```

   The demo's image is only on this machine, so **Include images** saves it into the zip (about 100 MB), and the zip needs nothing else.

2. **Rerun it.** Unzip it into a new folder, on this computer or on another one with Python 3.11 or newer and Docker, and run:

   ```bash
   python rerun.py
   ```

   After a line about the image, it prints one line per output:

   ```text
   Step 1  run 2   __demo__cleanup.__demo__preprocess v1    __demo__ctrl_01   clean.csv     same
   Step 2  run 4   __demo__cleanup.__demo__filter_cells v1  __demo__ctrl_01   filtered.csv  same
   Step 3  run 7   __demo__labeling.__demo__label v1        __demo__ctrl_01   labeled.csv   same
   Step 4  run 12  __demo__plotting.__demo__plot v1         __demo__ctrl_01   figure.png    same
   All 4 outputs are the same.
   ```

3. **Look inside.** The bundle's `README.md` lists each step with its method version, sample, image, parameters and output hashes. Each step's folder under `steps/` holds its code, the exact `docker run` it ran, and its logs.

::::

[Share Runs as a Bundle Anyone Can Rerun](../how-to/share-bundle.md) covers the options, what the receiver needs, and what to do when an output comes out `DIFFERENT`.

## Share the demo

Exporting a run sends a result. Sharing the project gives a collaborator its methods and environments, so they can build and run pipelines of their own. It does not carry samples: a collaborator registers them again from the data ([What sharing through git does not carry](../how-to/sharing-a-project.md#what-sharing-through-git-does-not-carry)). An exported run is the other way round: its zip always holds the samples it read. The full procedure is in [Share a Project](../how-to/sharing-a-project.md).

`wfc demo` keeps the demo's image on this machine. To share the project, push the image to an image registry, a server that stores container images so collaborators can download them, then check what a collaborator would still miss.

::::{div} wfc-steps

1. **Push the image.** The first `wfc push-env` in a project sets its registry. With a GitHub remote it proposes `ghcr.io/<owner>/<repo>` and shows what it will push before you confirm. Without a GitHub remote, or to use another registry, pass `--registry <base>`. Docker must be logged in to the registry first; `wfc share` prints the `docker login` line.

   ```bash
   wfc push-env wfc-demo-env      # or: wfc push-env --all
   ```

2. **Check the result.** `wfc share` prints one row per check and changes nothing:

   ```bash
   wfc share
   ```

   Each row that warns names the command that fixes it. Fix the rows in order and run `wfc share` again.

3. **See the image on GitHub.** Open your GitHub profile's **Packages** tab: the demo's environment is the package `<repo>/wfc-demo-env`. The repository's main page lists it under **Packages**. [See Your Images on GitHub](../how-to/see-your-images-on-github.md) explains each page.

::::

## Coming Back to the Demo, and Removing It

To come back to the demo after closing it, run `wfc canvas` in the project folder and open `http://127.0.0.1:8500/?pipeline=demo`. To rebuild the demo from scratch, for example after upgrading wfc, run `wfc demo --force`: it removes the existing demo and its runs first.

To take the demo out of the project:
```bash
wfc demo --remove
```

`wfc demo --remove` lists what it will delete and asks you to confirm. It removes everything the demo added: its modules, methods, samples, environment, runs and `demo-pipeline.json`. Add `--purge-image` to also delete the demo's Docker image. Cached output files stay in the cache until you run `wfc cache prune`.

Nothing you register yourself is removed, because names starting with `__demo__` are kept for the demo.

## Next Steps

To build a pipeline of your own, follow [Your First Pipeline](getting-started.md), then [Write a Method in Python](authoring-a-method-script.md). The demo's scripts under `.wfc/registry/methods/<module>/<name>/` are a second set of worked examples; copy them before you remove the demo.

To bring your own scripts in with an AI agent instead, see [Work with an AI Agent](work-with-an-ai-agent.md).
