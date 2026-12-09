<!-- Written by tools/gen_mcp_guide.py from plugins/wfc/skills/using-wfc/SKILL.md ("The model"). Edit the skill, then run the tool. -->
- **Project**: a folder holding `.wfc/`, where wfc keeps everything it manages. It is a git repository; wfc commits to it when you register things and never pushes.
- **Module**: a named group of methods, registered from a folder with a `module.yaml`.
- **Method**: one step of a pipeline, a folder holding a script (Python, R or bash) and a `method.yaml` that declares its inputs, outputs, parameters and env.
- **Sample**: a registered input file or folder. wfc keeps a copy, so the original can move. A sample name is registered once: for changed data, register it under a new name and pick that sample in the pipeline.
- **Env**: a registered container image a method runs in, built from a conda, pixi or uv environment, or your own image. Its record is committed with the project; the image stays on the computer that built it until `wfc push-env`.
- **Pipeline**: a JSON document wiring samples into methods, usually built in the canvas and run with `wfc run-pipeline` or from the canvas.
- **Run**: one step run on one sample, recorded with its code version, inputs, parameters and outputs.
- **Draft**: a method folder tried before it is registered. `wfc try` runs it on a sample, and a draft runs in the canvas like any method. Nothing a draft does is recorded or cached. A draft keeps one draft run: the results of every node that ran it in its latest pipeline (or `wfc try`). Running it in another pipeline replaces them all, so run every node and sample you want to compare in one pipeline, or register the method to keep results.

The working order is: **try or draft, then register, then run, then share.**
