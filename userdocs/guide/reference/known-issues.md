<!-- generated from pm_mvp::docs/consumer/reference/known-issues @ b56becb9cdc7; do not edit -->

# Known Issues

## Reference: Known Issues

These are known bugs in wfc 0.8.1, each with a way around it and the release planned to fix it.

:::{admonition} An AI agent can do this with you
:class: agent-tip

An agent with the wfc plugin knows these issues. When your wfc version has one, it uses the workaround and tells you it is doing so; see [Work with an AI Agent](../tutorials/work-with-an-ai-agent.md).
:::


## A step that reads several runs through references runs once per sample

When a node reads earlier runs through run references, and those runs were made for different samples, the node runs once for each of those samples, each time over all the referenced runs. History shows one run of the step for each sample. On the first run each of them computes; when the pipeline runs again, each reuses its own earlier run.

You can ignore the extra runs: each reads the same referenced runs. This one is planned for 0.9.0.


## A step can't combine the outputs of a step that runs once per sample

You see `Method node '<node>' (method=<method>) is sample-collapsed … a collapsed step cannot consume per-sample outputs of an upstream method step.` when a node fed by a fan-in input selector is also wired to a method that runs once per sample. The pipeline is refused before any step runs. Wired to the per-sample method alone, the node runs once per sample instead, so nothing is combined.

Run the per-sample steps as one pipeline, then combine their runs in a second pipeline with a run-reference node for each run, as step 8 of [Convert an Analysis into a Pipeline](../tutorials/convert-an-analysis.md#convert-it-by-hand) does. This one is planned for 0.9.0.

## wfc register-env --dry-run refuses an env you already have

On Windows and macOS, `wfc register-env <name> conda:<env> --dry-run` is refused:

```text
ERROR: --dry-run cannot show an installed conda env's recipe on this host: it is known only after the Linux solve. Register it without --dry-run and follow the phases; the log keeps every step.
```

Register it without `--dry-run`; each phase is printed and the log is kept under `.wfc/logs/register-env/`. No release is planned for the fix yet.


## Registering a conda env from Windows or macOS takes minutes

`wfc register-env <name> conda:<env>` on Windows or macOS takes about four minutes for an env of about 130 packages, and longer for a large one. Most of the time goes to solving the env again for Linux and to Docker writing the image; while it works, the command prints its phases.

Start it in the background and carry on. For a new env, a [pixi](https://pixi.prefix.dev/) env whose `pixi.lock` includes `linux-64` skips the solve. No release is planned for the fix yet.


## Two projects that register an environment under the same name lose each other's image

`wfc list-envs` shows `missing` for an environment, or a command stops with `env '<name>': its image sha256:… is not on this machine and was never pushed to a registry, so it cannot be pulled`, after another project on the same computer registered an environment with the same name. Its build replaced the image yours used. The `first-pipeline` environment of [Your First Pipeline](../tutorials/getting-started.md) and the demo's environment are named the same in every project.

Give each project's environments a name of their own, such as `<project>-<env>`. A project that has already lost an image registers that environment again under such a name, points its methods' `env:` at the new name, and registers those methods again. Registering it again under the old name would take the image from the other project. No release is planned for this fix.

## A run fails because Snakemake could not lock the project

A pipeline fails before any step runs, with a message that starts `Snakemake could not lock the project directory.` and ends:

```text
If nothing is running in this project, delete the folder .snakemake/locks and run again.
```

wfc removes a lock left by a pipeline that is no longer running, but it leaves alone a lock from before 0.8.1, a lock left by a Snakemake that wfc did not start, and a lock left by a run of wfc inside WSL or a container that restarted mid-run. Snakemake is the engine wfc runs a pipeline's steps with.

When nothing is running in the project, delete the folder `.snakemake/locks` once and run again. No release is planned for the fix.


## Two machines cloned from one image can remove each other's lock

Two machines cloned from one image that keep the same machine id and name, and run pipelines in one shared project folder, look like one machine to wfc, so one can remove the other's lock while its pipeline runs.

Don't run pipelines in one project from two such machines at the same time. No release is planned for the fix.


## A pipeline that shares a sample with a running pipeline fails at once

While one pipeline runs, a second pipeline in the same project that uses one of its samples fails before any step starts, even when every step would be reused from the cache:

```text
Snakemake could not lock the project directory. wfc left its lock in place because pipeline <id> may still be running here.
```

Wait for the first pipeline to end, or stop it, then run again. Don't delete `.snakemake/locks` while it runs. This one is planned for 0.9.0.


## On the page that watched a run, a step can show as finished too early

On the canvas page that watched a run, a step with several samples can show as finished after its first sample ends, while its other samples are still to run. Its later results are not shown on that page.

Reload the page, or look at the pipeline's runs in History. No release is planned for the fix yet.


## After Stop, a step can still show as cached

After you stop a run, the canvas page that watched it stops updating. A step that showed as cached, and whose other samples the stop cancelled, still shows as cached there; History shows it cancelled.

Reload the page, or look at the pipeline's runs in History. No release is planned for the fix yet.


## An ended pipeline opened in the canvas shows no statuses

A pipeline that has ended, opened in the canvas from History, shows its nodes with no run status. Only a pipeline that is still running shows them, with **Watch in Canvas**.

Read each step's outcome in History. This one is planned for 0.9.0.


## A canvas page stays on queued or running after its server stops

When the `wfc canvas` server stops, an open page keeps showing its run as queued or running and says nothing.

Start `wfc canvas` again and read the pipeline's outcome in History. No release is planned for the fix yet.
