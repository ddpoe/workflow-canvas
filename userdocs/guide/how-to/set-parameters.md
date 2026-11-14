<!-- generated from pm_mvp::docs/consumer/how-to/set-parameters @ 70be6fa65cb5; do not edit -->

# Set Parameters

## Setting Parameters

Click a method node to open it in the Inspector. The header shows the method name, its module and env, and the version the node runs: **latest**, **pinned** or **DRAFT**. The **Config** tab lists the node's parameters, each with its type next to its name. Required parameters are marked `*`; hover the `?` for a parameter's description.

![A method node selected on the canvas, with the inspector panel showing its header and the parameter form controls](../_images/builder-inspector.png)

**Edit a value.** Each parameter row has a padlock. An open padlock (🔓) means the row can be edited: change the value and press Enter, or click ✓, to lock it in. A closed padlock (🔒) means the value is locked in: click ✎ to unlock the row again. The control matches the parameter's type: a toggle for booleans, a dropdown for a fixed set of choices, a number box for `int` and `float`, a text box for strings (⤢ expands it to several lines, where Ctrl+Enter locks the value in), and JSON for `list` and `dict`. If the type does not accept a value, the row says why and stays unlocked.

In the video, a node of the demo pipeline is opened in the Inspector, one of its values is changed, and Enter locks it in.

<video controls playsinline preload="metadata" style="display:block;width:100%;max-width:860px;margin:1rem auto;"><source src="../videos/builder-edit-parameter.webm" type="video/webm"></video>

A parameter you never set runs with the method's declared default.

**Lock All** at the top of the parameter list locks every unlocked row on the node; it works like **Lock All** in the Runs Preview (see [Check and Run a Pipeline](check-and-run.md)).

To try several values for a parameter, or give one sample its own values, see [Sweep Values and Override Samples](sweep-values.md). To share one value across many rows, see [Share a Value with Pipeline Variables](pipeline-variables.md).

### Pick a Column

Some text parameters offer a list of names from the upstream step, such as its column names. Click the chevron to pick one, or type any value, then lock the row.

:::{figure} ../_images/builder-column-picker.png
:alt: The Inspector on a step of the demo pipeline with a parameter's list open: the names the step before it offers, some under Fixed and one, ticked, under Built from another parameter

A parameter on the demo pipeline's `summarize` step, with the column names the step before it offers.
:::

A method offers such a list when its `method.yaml` declares it: see [Offer Names to Pick From](pick-columns-in-the-canvas.md).
