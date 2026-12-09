<!-- generated from pm_mvp::docs/consumer/how-to/open-samples-and-outputs-in-a-notebook @ b43051d4d3ca; do not edit -->

# Open Samples and Run Outputs in a Notebook

## Overview

A `wfc jupyter` session can read your project's samples, run outputs and drafts from a notebook. `wfc_client.connect()` returns the project; samples, runs and drafts answer with file paths that you open with whatever library you like. wfc does not copy the data into the notebook, and the paths are read-only.

The env needs `jupyterlab` and `wfc-client` 0.4.0b1 or later (Python 3.9 or later).

## Open a notebook

```bash
wfc jupyter myenv
```

The session opens JupyterLab in the project's `notebooks/` folder (created when missing) and writes a starter notebook there, named for what the session opened. Starting the same combination again reuses that notebook and keeps your cells; wfc rewrites only the top cell, which holds the command that opens the session again. `--notebook-dir DIR` opens another folder, and `wfc jupyter --notebook <file>` opens the session a starter notebook was made by. Notebooks stay in their folder when the session ends.

A session started with `--method DIR --module M` is wired to that method: the starter notebook has a first cell that reads the step's inputs and parameters (`RunContext()`; see [wfc-client Python API](../reference/wfc-client-api.md)).

## Read a sample

```python
import wfc_client

project = wfc_client.connect()
project.samples()                     # every registered sample
sample = project.get_sample("cells")
sample.path                           # the sample's read copy, under its registered name
```

The path is a read-only copy wfc keeps for reading. Open it with pandas, tifffile or any other library.

## Read a run's output

```python
run = project.get_run(412)                      # a run id, as `wfc runs` lists it
run.output("masks")                              # the path of the `masks` output
project.get_method("__demo__plotting.__demo__plot").latest(sample="cells").output("figure")
```

`project.runs(method=..., sample=..., status=...)` lists runs, oldest first. A run that reused an earlier result answers with that run's output. For a directory output the path is its folder.

## Read a draft's results

A draft step is named by its draft string, `draft:<module>.<method>/<node>@<sample>`. `wfc runs` lists each draft step that exists, with its draft string.

```python
step = project.get_run("draft:__demo__plotting.__demo__plot/plot@cells")
step.output("figure")        # the path in the draft's folder
```

`project.get_draft("module.method")` returns the draft's latest run with all its `steps`. Only the latest try of a draft is kept: the next try of the draft replaces its results. To keep one, copy it out first:

```bash
wfc export --run draft:__demo__plotting.__demo__plot/plot@cells --slot figure --dest results/figure.png
```

## When a file is not on this machine

A sample or an output that is in the archive and not on this computer is refused with the command to run on your computer, in a terminal outside the notebook:

```
Run 412, output 'masks' (content_hash=<hash>) is not on this machine. Run `wfc cache pull --run 412 --slot masks` on the host, then ask again.
```

For a sample the message reads: "The read copy of sample 'cells' is not on this machine. Run `wfc cache pull --sample cells` on the host, then ask again."

Run the command, then ask again. `wfc cache pull --sample NAME` does the same for a sample's read copy ([Cache and Export Commands](../reference/cli-cache-export.md#wfc-cache-pull)).

## When the session lost its connection to wfc

If the window you started the session from is closed or wfc stops, the notebook can still open files you already have, and its lookups fail with the reader's message:

```
This session has lost its connection to wfc, so it can't look up runs and samples.
Files you already have open still work. Save your work. <how to start the session again>
If the window you started the session from is gone, `wfc sessions` shows the disconnected session and `wfc close-sessions --disconnected` closes it.
Cause: <cause>.
```

Start the session again with the command the notebook's top cell holds (`wfc jupyter --notebook <file>`), and close the old one with the two verbs above. A session started without lookups says so in the window it was started from (`This session was started without run and sample lookups.`); `wfc_client.connect("<project folder>")` still works in Python on your computer, outside the session. wfc restarts its own lookups once by itself, so a brief failure is not shown.

## Next steps

- Every method of the reader: [wfc-client Python API](../reference/wfc-client-api.md).
- Try a method on a sample from the command line: [Draft from the Command Line](draft-from-the-command-line.md).
- Copy a run's output into a folder you own: [wfc export](../reference/cli-cache-export.md#wfc-export).
