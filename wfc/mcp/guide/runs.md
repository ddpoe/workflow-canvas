A pipeline is one run of a document; it has a pipeline id. Each step it runs on each sample is a run, with a run id. A step whose inputs, code, parameters and env match an earlier run reuses that run's results from the cache.

- **Start it.** `run` starts a pipeline from a document and returns its pipeline id at once; with `wait_seconds` (up to 45) it waits for the pipeline to end, then says how far it got. `cancel` stops a pipeline or an env build.
- **Find it.** `list` with `what` set to `runs` or `pipelines` lists them, newest first, filtered by status, pipeline, method and sample. `status` tells whether a pipeline (or an env build) is still running, and how far it got.
- **What it made.** `show_run` gives a run's parameters, metrics and outputs. `view` shows one output: an image as the image itself, a table or text as its first rows.
- **Why it failed.** `logs` gives the last lines of a run's stderr and stdout. Most failures are in the method's script or its data: fix the method folder, try it as a draft, register it again (a new version), then run the pipeline again. A node with no version pinned runs the newest version.
- **Keep it.** `annotate_run` tags a run, marks it a favourite or archives it. `export` copies a run's outputs out of wfc.

A long result ends with a line naming what was left out.
