<!-- generated from pm_mvp::docs/consumer/how-to/wire-a-pipeline @ b0968a9790da; do not edit -->

# Wire a Pipeline

## Find Your Way Around the Builder

The Builder has four parts.

:::{figure} ../_images/builder-four-parts.png
:alt: The Builder with the demo pipeline loaded and its four parts outlined and numbered: 1 Method list on the left, 2 Canvas in the middle, 3 Inspector on the right, 4 Runs Preview along the bottom

The four parts of the Builder, here with the demo pipeline loaded.
:::

::::{div} wfc-steps

1. **Method list**

   On the left: what you can put on the canvas. Every registered method is listed here under its module.
2. **Canvas**

   In the middle: the pipeline. Each box is a node, and each line carries one node's output to the next node's input, from left to right.
3. **Inspector**

   On the right: the details of the node you clicked.
4. **Runs Preview**

   Along the bottom: every run the pipeline will start. [Check and Run a Pipeline](check-and-run.md) covers it.

::::

The sections below build a pipeline in the order you would: bring the samples in, add the steps and connect them, then choose versions and save the pipeline.


## Bring In Your Samples

A pipeline's data comes in through **system nodes**. Every method node needs something connected upstream of it, so each chain starts at a system node; Validate reports a method node with nothing feeding it.

**Input Selector** feeds registered samples into the pipeline. Select the node, pick samples on the **Select Inputs** tab and click **Accept Selection**. The **Settings** tab sets the node's label and whether the samples fan out (one run per sample, the default) or fan in (one run for all of them); see [Fan Out and Fan In](fan-out-and-fan-in.md).

:::{figure} ../_images/builder-input-selector.png
:alt: The demo's Input Selector node with its parts labelled: what kind of node it is, the FAN-OUT tag meaning one run per sample, its output of 3 csv samples, and the list of the three demo samples it feeds in

The demo pipeline's Input Selector, feeding three samples into the pipeline.
:::

The node lists the samples it feeds in. Its **FAN-OUT** tag means each sample goes through the pipeline separately: every step after it runs once per sample.


## Add Steps and Connect Them

**The method list.** At the top are the two system nodes, **Input Selector** and **Run Reference**, then the Pipeline Variables panel, then every registered method grouped by module. Each module has a colour, and its nodes on the canvas have the same colour. Type in **Search methods...** to filter by method or module name. Click a method to expand its input and output slots (fan-in inputs are marked `MULTI`); the **i** button shows its description and parameters.

**Add a node.** Drag a system node or a method from the method list onto the canvas. In the video, a method is dragged from the method list and dropped on an empty part of the demo pipeline's canvas, where it becomes a new node.

<video controls playsinline preload="metadata" style="display:block;width:100%;max-width:860px;margin:1rem auto;"><source src="../videos/builder-drag-method.webm" type="video/webm"></video>

**Connect nodes.** Drag from an output slot to an input slot. An input slot takes one connection.

A script does not have to be registered before you try it in a pipeline: see [Draft in the Canvas](draft-in-the-canvas.md).


## What Is on a Node

A method node is one step of the pipeline. It shows its input slots on the left and its output slots on the right, each labelled with its file type (`csv`, `h5ad`, `dir`, ...) and coloured by that type, so slots of the same type share a colour.

:::{figure} ../_images/builder-node-parts.png
:alt: A method node of the demo pipeline with its parts labelled: method name, module, environment, version, the input data and the output labeled with their csv file types, and the status line reading 2 params

A method node of the demo pipeline, before a run.
:::

- **Method name**, at the top.
- **Module**: the module the method belongs to. The node's header has the module's colour.
- **Env**: the environment the step runs in, a container that holds the software the script needs.
- **Version**: which version of the method the node runs (see [Choose a Method's Version](#choose-a-methods-version)).
- **Input**, on the left, and **output**, on the right, each with its name and file type. A line from one node's output to another node's input passes that file on. Hover over the ⓘ beside a file type for a description.
- **Status line**, at the bottom. Before a run it gives the number of parameters; during and after a run it gives the step's status. **expand** beside it lists the parameters and their values on the node.


## Build on an Earlier Run

**Run Reference** feeds an output of a finished run into the pipeline, so you can build on earlier results without re-running them. Select the node, choose a completed run on the **Select Run** tab (expand a run to see its parameters and outputs) and click **Accept Selected Run**. The **Output** tab sets the node's label and shows the chosen run. The quickest way to add one is **Reference in Canvas** on a run in History (see [From History Back to the Builder](browse-history.md#from-history-back-to-the-builder)).


## Choose a Method's Version

A method node follows the newest registered version of its method, and its header shows the version number it runs on, with a filled green dot while that is the newest and a hollow grey ring when the node is pinned to an older one; hover the number to see which.

:::{figure} ../_images/builder-node-version.png
:alt: Close-up of a demo node's header: the VERSION badge reads v1 with a filled green dot

The version badge on a node of the demo pipeline: `v1`, with the green dot of the newest version.
:::

To run an older version, select the node and pick it from the version dropdown in the Inspector (`v1`, `v2`, ...); the node pins that version, draws that version's inputs, outputs and parameters, and keeps its cached results when a newer version is registered. Picking the newest again makes the node follow it. The Inspector shows **latest** or **pinned** beside the version, and **Open in Registry ↗** opens that version in the Registry tab.

:::{figure} ../_images/builder-inspector-version.png
:alt: The Inspector's header for a demo node: the version dropdown reading v1 latest with a green dot, beside Open in Registry

The same version in the Inspector's header, where you choose it.
:::

[Versions stay runnable](write-a-method.md#versions-stay-runnable) says when registering adds a version.


## Remove, Undo, Clear

Select a node and press Backspace, right-click it and choose **Delete Node**, or use the delete button on the node or in the Inspector. Hover over a connection to delete it. **Ctrl+Z** undoes and **Ctrl+Y** (or **Ctrl+Shift+Z**) redoes; the toolbar has matching buttons. **Clear** empties the canvas. **Tidy** lays out every node in pipeline order. Loading a pipeline (Import, Open in Canvas, Watch in Canvas, the demo, or an agent's drawing) and Tidy are one undo step each, so **Ctrl+Z** after a load brings back the canvas as it was, its name and variables included. Moving a node is not undone.


## Name, Save and Load a Pipeline

**Name the pipeline** in the text field in the toolbar. The name titles the pipeline's row in History's Pipelines view.

**Export** downloads the canvas as a pipeline JSON file named after the pipeline, which you can run with `wfc run-pipeline` (see [Use the Command Line](cli-hub.md)). **Import** loads a pipeline JSON file and replaces the canvas.

<!-- group_index: nested pages -->
```{toctree}
:hidden:

/how-to/set-parameters
/how-to/sweep-values
/how-to/fan-out-and-fan-in
/how-to/pipeline-variables
```
