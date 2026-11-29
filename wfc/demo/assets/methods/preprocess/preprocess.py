"""Demo method: preprocess — drop rows without a usable measurement.

This script is a worked example of the wfc-client authoring contract:

- ``@wfc.method`` marks the entry point; wfc calls it with ``ctx``.
- Input files arrive via ``ctx.input("<slot>")`` — the slot name must match
  an input declared in this method's method.yaml (here: ``data``).
- Every ``ctx.params`` read maps to a param declared in method.yaml
  (here: ``drop_na``, ``value_column``).
- Every ``ctx.save_artifact("<name>", path)`` maps to an output slot
  declared in method.yaml (here: ``clean``).
"""
import csv

import wfc_client as wfc


@wfc.method
def preprocess(ctx):
    # ctx.input("data") -> the path of the file wired into the "data" input.
    data = ctx.input("data")
    with open(data, newline="") as f:
        rows = list(csv.DictReader(f))
    # What a step prints shows in the Inspector's Output tab as it runs.
    print(f"Read {len(rows)} rows from {data.name}.")
    fieldnames = list(rows[0].keys()) if rows else ["id", "intensity", "area", "quality"]

    # Params: each key mirrors the `params:` block in method.yaml.
    drop_na = ctx.params.get("drop_na", True)
    value_column = ctx.params.get("value_column", "intensity")

    clean = []
    for row in rows:
        if drop_na:
            try:
                float(row.get(value_column, ""))
            except (TypeError, ValueError):
                continue  # missing / non-numeric measurement -> drop the row
        clean.append(row)
    if drop_na:
        print(f"Missing or non-numeric {value_column}: dropped "
              f"{len(rows) - len(clean)} rows, kept {len(clean)}.")
    else:
        print(f"drop_na is off: dropped 0 rows, kept {len(clean)}.")

    # Outputs: write into ctx.workdir, then declare the file under the
    # output-slot name from method.yaml. Downstream nodes connect to "clean".
    out_path = ctx.workdir / "clean.csv"
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(clean)
    ctx.save_artifact("clean", out_path)
    print(f"Wrote {out_path.name}.")

    # Metrics appear in the run's Metrics tab.
    ctx.log_metric("rows_in", len(rows))
    ctx.log_metric("rows_out", len(clean))


if __name__ == "__main__":
    wfc.run()
