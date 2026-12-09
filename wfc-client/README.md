# wfc-client

Tier-1 sugar for writing [Workflow Canvas](https://github.com/ddpoe/workflow-canvas) (`wfc`) methods.

`wfc-client` is the *opt-in ergonomic* way to write a wfc method. The
canonical interface is the Tier-2 env-var + file contract — `wfc-client`
is a thin wrapper over it with one small dependency, `axiom-annotations`,
whose markers narrate `wfc.run()`. It never installs `wfc`, pandas, or a
scientific stack into your environment, and it never copies, reads, or
serializes your data bytes: it is a metadata recorder.

```python
import wfc_client as wfc

@wfc.method
def qc(ctx):
    clean_path = ctx.workdir / "clean.csv"
    # ... write your file with whatever library you like ...
    ctx.save_artifact("clean", clean_path)
    ctx.log_metric("kept_rows", 100)

if __name__ == "__main__":
    wfc.run()
```

## The `ctx` surface

| Member | Purpose |
|---|---|
| `ctx.input(slot)` | The file connected to an input, as a `Path` (`None` when an optional input has nothing connected). For an input declared `multiple: true`, a `list[Path]`. A single path also answers `[0]`, so scripts written for the list keep working. Naming an input the method does not declare raises an error that lists the declared inputs. |
| `ctx.params` | Parsed params dict. |
| `ctx.workdir` | Scratch dir at `WFC_RUN_DIR/_workdir/` (auto-created). |
| `ctx.run_dir` | `WFC_RUN_DIR` (advanced). |
| `ctx.save_artifact(name, path)` | Record that `path` is the declared output `name`. Path only. |
| `ctx.log_metric(name, value)` | Record a scalar metric. |

At `wfc.run()` exit, `wfc-client` writes one `_wfc_results.json` manifest
of `{outputs, metrics}` with run-dir-relative paths. The host reads it.

Exactly one `@wfc.method` per method module is required.

## Reading a project

From a `wfc jupyter` session, or Python on the machine that holds the project:

    import wfc_client

    project = wfc_client.connect()
    project.get_sample("cells").path               # the sample's read-only copy
    project.get_run(412).output("masks")           # a recorded run's output
    project.get_run("draft:mod.method/node@cells").output("figure")   # a draft step

Every answer is a path; wfc-client never opens your data. A file that is not on this machine is refused with the `wfc cache pull` command to run on the host. `connect()` is refused inside a pipeline step, which gets its data through `ctx.input`. Python 3.9 or later.
