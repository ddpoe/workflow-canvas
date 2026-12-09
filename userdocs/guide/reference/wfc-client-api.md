<!-- generated from pm_mvp::docs/consumer/reference/wfc-client-api @ 1f256eef07d3; do not edit -->

# wfc-client Python API

## Overview

`wfc-client` is a separate, optional helper library for Python method scripts: it reads a script's inputs and parameters and records its outputs and metrics. It is its own package, installed in the method's environment, and not part of wfc. A script does not need it: it can read the environment variables and write the files itself, as the [Method Script Contract](method-script-contract.md) describes. Import it as `wfc`:

```python
import wfc_client as wfc
```

For a walkthrough of a complete method script, see [Write a Method in Python](../tutorials/authoring-a-method-script.md).

A second part reads a project from a notebook or a script: samples, runs, methods and drafts, as paths. See [Open Samples and Run Outputs in a Notebook](../how-to/open-samples-and-outputs-in-a-notebook.md). It needs Python 3.9 or later and ships with wfc-client 0.4.0b1, the version that goes with wfc's beta.

## Entry Point

```{eval-rst}
.. autofunction:: wfc_client.method(func)

.. autofunction:: wfc_client.run
```

## Run Context

```{eval-rst}
.. autoclass:: wfc_client.RunContext
   :members: workdir, input, save_artifact, log_metric
```
Outside a step, `RunContext()` raises an error that names `wfc run-step` and `wfc jupyter --method`. `ctx.input(slot)` for a slot the method does not declare lists the declared inputs.

## Read a Project

```{eval-rst}
.. autofunction:: wfc_client.connect

.. autoclass:: wfc_client.Project
   :members: samples, get_sample, methods, get_method, runs, get_run, get_draft

.. autoclass:: wfc_client.Sample
   :members: path

.. autoclass:: wfc_client.Run
   :members: output

.. autoclass:: wfc_client.Method
   :members: latest

.. autoclass:: wfc_client.Draft

.. autoclass:: wfc_client.DraftStep
   :members: output

.. autoexception:: wfc_client.ReaderError
```

In a `wfc jupyter`, `wfc shell` or `wfc exec` session `connect()` reads the project through the session; on your computer it reads the project's records directly, read-only; inside a recorded pipeline step it is refused, because a step gets its data through its declared inputs.
