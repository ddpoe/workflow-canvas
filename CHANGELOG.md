# Changelog

Notable changes to Workflow Canvas. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.9.0b1] — 2026-12-08

### Upgrading
- Update the wfc plugin in Claude Code to get `wfc mcp` set up; the plugin carries its configuration.
- A pipeline file with a link that names no output (no `source_slot`) from a method with several outputs is now refused at check, naming the method's outputs; before, it was refused only when the step ran. Set `source_slot` on the link, or connect it to an output in the canvas.
- wfc now requires `wfc-client` 0.4.0b1. Methods keep working with the `wfc-client` their env already has. To read your project from a notebook (below), the env needs `jupyterlab` and `wfc-client` 0.4.0b1 or later: install it in the env and run `wfc register-env <name> --force`.

### Added
- **Work with wfc from an AI app with no terminal.** `wfc mcp` is an MCP server for Claude Desktop, Claude Code and other agent apps. An agent can look up what you registered, check, run and stop pipelines, read results and logs, register methods, samples and environments, try drafts, and export. It can start the canvas for your project, and it draws pipelines into your open canvas. The wfc plugin sets it up for Claude Code.
- **An agent's pipeline replaces your canvas only when you say so.** A bar offers Load or Dismiss, and it warns before overwriting changes you made. Every load and the new **Tidy** layout button is one Ctrl+Z away, name, variables and bindings included. You can load a pipeline while another one is still running.
- **Register an environment from the Envs tab.** Pick conda, pixi, a uv project, a lock file or your own image, see the plan, watch the build log, and cancel. `wfc register-env` names the build's current step and takes `--verbose`. `uv:<folder>` is a new spec.
- **`wfc run-pipeline --detach`** gives your terminal back. **`wfc pipelines`** lists your pipelines and what each is doing.
- **Read your samples, run outputs and drafts from a notebook.** In a `wfc jupyter` session, `wfc_client.connect()` returns the project: samples, runs and drafts answer by name with read-only file paths, which you open with any library. The session opens in the project's `notebooks/` folder with a starter notebook, and keeps your notebooks when it ends. A sample or output that is only in the archive is refused naming the `wfc cache pull` command that brings it here.
- **Find and close sessions.** `wfc sessions` lists the project's running `wfc jupyter`, `wfc shell` and `wfc exec` sessions, and says which ones lost the window they were started from; `wfc close-sessions` closes them.

### Changed
- **One check everywhere.** Validate, `wfc check-pipeline` and the agent give one verdict. A link that names no output from a method with several outputs is refused at check, not mid-run. Each refusal in the Validate banner selects its node.

### Fixed
- Two pipelines that share a sample run side by side. Before, the second failed before any step started (`Snakemake could not lock the project directory. wfc left its lock in place because pipeline <id> may still be running here.`).
- A pipeline that has ended, opened in the canvas from History, shows how each step ended, as Watch does for one that is still running.
- `wfc cancel` no longer reports a pipeline stopped when it could not stop its engine.

### Known issues
Each is on the guide's Known Issues page with its way around it.
- A step that reads several runs through references, made for different samples, runs once per sample, each time over all the referenced runs; on a first run each of those runs computes. Ignore the extra runs. Planned for 0.9.0.
- A step can't combine the outputs of a step that runs once per sample (`… is sample-collapsed … a collapsed step cannot consume per-sample outputs of an upstream method step.`): run the per-sample steps as one pipeline, then combine their runs in a second pipeline with a run-reference node for each run. Planned for 0.9.0.
- `wfc register-env <name> conda:<env> --dry-run` is refused on Windows and macOS (`--dry-run cannot show an installed conda env's recipe on this host …`): register it without `--dry-run` and follow the phases; the log keeps every step. No release is planned for the fix yet.
- Registering a conda env from Windows or macOS takes about four minutes for an env of about 130 packages, longer for a large one: most of it is the Linux solve and Docker writing the image. Start it in the background; for a new env, a pixi env whose `pixi.lock` includes `linux-64` skips the solve. No release is planned for the fix yet.
- Two projects on one computer that register an environment under the same name lose each other's image (`… is not on this machine and was never pushed to a registry, so it cannot be pulled`): name each project's environments `<project>-<env>`. No release is planned for the fix yet.
- A run fails with `Snakemake could not lock the project directory.` after a lock left from before 0.8.1, by a Snakemake wfc did not start, or by a run inside WSL or a container that restarted mid-run: when nothing is running in the project, delete the folder `.snakemake/locks` once, as the message says. No release is planned for the fix.
- Two machines cloned from one image that keep the same machine id and name, running pipelines in one shared project folder, can remove each other's lock: don't run one project from two such machines at the same time. No release is planned for the fix.
- On the canvas page that watched a run, a step with several samples can show as finished after its first sample ends, and its later results don't reach that page: reload the page, or look at the pipeline's runs in History. No release is planned for the fix yet.
- After Stop, the canvas page that watched the run stops updating: a step that showed as cached, and whose other samples the stop cancelled, still shows as cached there. Reload the page, or look at the pipeline's runs in History. No release is planned for the fix yet.
- A canvas page whose server stopped stays on queued or running and says nothing: start `wfc canvas` again and read the pipeline's outcome in History. No release is planned for the fix yet.
- In Windows PowerShell 5.1, `--params` written as JSON in single quotes is refused with `--params is not JSON …`: PowerShell 5.1 drops the double quotes inside before wfc sees them. That includes `wfc run-method … --params '{"n": 3}'` and the `wfc jupyter` command at the top of a session's starter notebook. Run the command in PowerShell 7 or Git Bash, or in PowerShell 5.1 write each `"` inside the quotes as `\"` (`--params '{\"n\": 3}'`). No release is planned for the fix yet.

## [0.8.1] — 2026-11-29

### Upgrading
- An existing demo keeps its old scripts: run `wfc demo --force` to get the new ones.
- A pipeline file with a link that names no input (no `target_slot`) into a method with several inputs is now refused at check, with a message that lists the method's inputs; before, it ran with the link feeding an input named `data`. Set `target_slot` on the link, or connect it to an input in the canvas.

### Added
- `wfc doctor` shows the installed version and whether a newer one is out. Other commands print one line on stderr, at most once a day for each new version, when one is out; scripts, `--json` output and CI never see it. `run-pipeline`, `register-env` and `try` refresh the check in the background once a day. `[updates] check = false` turns it all off.

### Changed
- The guide's [Install Workflow Canvas](https://workflow-canvas.readthedocs.io/en/stable/install.html) page ends by creating a project and running `wfc doctor` in it, so the install is checked with Docker and git before the first tutorial.
- The pipeline summary line starts `Total:` where it said `Total runs:`, and counts steps that ran as drafts: `Total: 6 (2 draft steps) | Passed: ...`.
- `wfc run-pipeline` refuses a project with uncommitted changes to tracked files before it starts, in the words the canvas and `wfc doctor` use, and writes nothing. Commit or stash first.

### Fixed
Fixes from converting an analysis into a pipeline:
- **What wfc prints is true.** `wfc show-run` prints only paths that exist, and for a run that was a cache hit it prints `no logs: cache hit of run N`. The step handoff line reads `resolve_input: RUN-FOLDER (run N)`, not `ARCHIVE`. `wfc run-pipeline` and `wfc check-pipeline` print a line for each node that runs a draft, as a warning when the method has a registered version.
- **The terminal behaves as the canvas does.** `wfc check-pipeline` and `wfc run-pipeline` give one verdict for a link whichever key names its slot.
- **Drafts.** A draft node's `folder` can be written relative to the project root. A draft whose `helpers:` lists a file outside its method folder is refused before it runs, naming the file and the fix. A dead `wfc try` no longer blocks the next one; after the next try nothing of the killed try is left.
- **Registering a conda env from Windows or macOS.** An env made with `conda create --clone` is refused before any build, naming the env it was cloned from. A channel written with a platform suffix (`conda-forge/win-64`) is solved from the channel itself. `--dry-run` with an installed env is still refused, with advice that works on your host. Registration no longer creates a container to read the solved package list; two timed registrations of one env on Windows took 3 min 49 s and 3 min 53 s, against 5 min 09 s before.
- **The demo.** The demo's steps print what they read, drop and write, so the Inspector's Output tab shows a log on a demo run. The demo's `plot` draws its threshold line only for `intensity`, the column `label` splits on.

Fixes on the canvas and in stopping a run:
- **Every node shows its own status.** A node the pipeline never reached, or that was interrupted, says why it did not run (not run, interrupted, engine failed, stopped by you, an upstream step failed), in History's words. A node with some samples cancelled reads cancelled, with the reason; a step with some samples reused and some run shows as succeeded. History gives each cancelled run in the Descendants view its own reason.
- **A connection drawn on the canvas is the one that runs.** A link the canvas draws into an input is not refused by the engine with a misleading message. Links name their ends with `source_slot` and `target_slot`; files with `sourceHandle` and `targetHandle` still load.
- **Stopping a run.** On Linux, cancelling a running pipeline no longer records its steps as failed. After a stop or a killed server, the next run in the project starts: wfc removes the engine's lock once the engine that held it is gone. `wfc run-pipeline`'s summary after a stop reads the pipeline's final status.
- **Also fixed.** History lists a pipeline none of whose steps started at the right time. A failed run's error banner no longer covers the canvas. The canvas zooms out to 25%, so a pipeline opened from History fits in view.

### Known issues
Each is on the guide's Known Issues page with its way around it.
- `wfc register-env <name> conda:<env> --dry-run` is refused on Windows and macOS (`--dry-run cannot show an installed conda env's recipe on this host …`): register it without `--dry-run` and follow the phases; the log keeps every step. No release is planned for the fix yet.
- Registering a conda env from Windows or macOS takes about four minutes for an env of about 130 packages, longer for a large one: most of it is the Linux solve and Docker writing the image. Start it in the background; for a new env, a pixi env whose `pixi.lock` includes `linux-64` skips the solve. No release is planned for the fix yet.
- A step that reads several runs through references, made for different samples, runs once per sample, each time over all the referenced runs; on a first run each of those runs computes (0.8.0's notes called them cache hits). Ignore the extra runs. Planned for 0.9.0.
- A step can't combine the outputs of a step that runs once per sample (`… is sample-collapsed … a collapsed step cannot consume per-sample outputs of an upstream method step.`): run the per-sample steps as one pipeline, then combine their runs in a second pipeline with a run-reference node for each run. Planned for 0.9.0.
- Two projects on one computer that register an environment under the same name lose each other's image (`… is not on this machine and was never pushed to a registry, so it cannot be pulled`): name each project's environments `<project>-<env>`. No release is planned for the fix yet.
- A run fails with `Snakemake could not lock the project directory.` after a lock left from before 0.8.1, by a Snakemake wfc did not start, or by a run inside WSL or a container that restarted mid-run: when nothing is running in the project, delete the folder `.snakemake/locks` once, as the message says. No release is planned for the fix.
- Two machines cloned from one image that keep the same machine id and name, running pipelines in one shared project folder, can remove each other's lock: don't run one project from two such machines at the same time. No release is planned for the fix.
- A pipeline that shares a sample with a pipeline already running in the project fails before any step starts (`Snakemake could not lock the project directory. wfc left its lock in place because pipeline <id> may still be running here.`): wait for the first to end, or stop it, then run again; don't delete `.snakemake/locks` while it runs. Planned for 0.9.0.
- On the canvas page that watched a run, a step with several samples can show as finished after its first sample ends, and its later results don't reach that page: reload the page, or look at the pipeline's runs in History. No release is planned for the fix yet.
- After Stop, the canvas page that watched the run stops updating: a step that showed as cached, and whose other samples the stop cancelled, still shows as cached there. Reload the page, or look at the pipeline's runs in History. No release is planned for the fix yet.
- An ended pipeline opened in the canvas from History shows no run statuses: read each step's outcome in History. Planned for 0.9.0.
- A canvas page whose server stopped stays on queued or running and says nothing: start `wfc canvas` again and read the pipeline's outcome in History. No release is planned for the fix yet.

## [0.8.0.post1] — 2026-11-10

### Upgrading
- wfc's own code is the same as 0.8.0: this release republishes it with the plugin's new skills and the guide's install page. After upgrading wfc, update the wfc plugin too. In Claude Code: `/plugin marketplace update workflow-canvas`, then `/plugin`, the Installed tab, wfc, Update now. In Codex: `codex plugin marketplace upgrade workflow-canvas`, then a new thread.

### Added
- The guide has an [Install Workflow Canvas](https://workflow-canvas.readthedocs.io/en/stable/install.html) page: Docker, git and Python 3.12, then wfc with uv or conda, and what a wrong Python makes pip say.
- [Your First Pipeline](https://workflow-canvas.readthedocs.io/en/stable/tutorials/getting-started.html) shows how to make the method's environment as a uv project, for readers who have no conda.
- The `wfc` plugin's skills set up a user who has no wfc yet. The agent checks what the computer has, gives the link for each missing piece (uv or conda for Python 3.12, Docker, git), asks where the project should go, installs wfc into an environment of its own in that folder once you agree, and remembers where it is. It runs an installer for you only after showing you the command and getting your yes.

### Changed
- The `wfc` plugin's skills check `wfc --version` against the version they are written for. When your wfc is newer, the agent says the plugin looks out of date and gives the update for Claude Code or Codex; when it is older, it suggests upgrading wfc. It asks before running either.
- When `wfc` is not found in the agent's shell, the skills look for an install that is not active there (the project's `.venv`, a conda env) before anything else, and do not install a second copy.

### Known issues
0.8.0's known issues below still apply, each planned to be fixed in 0.8.1 unless it says otherwise; the guide's Known Issues page has the way around each. One is new:
- Two projects on one computer that register an environment under the same name lose each other's image. Name each project's environments `<project>-<env>`.

## [0.8.0] — 2026-11-09

### Upgrading
- 0.8.0 includes everything in 0.8.0b1, 0.8.0b2 and 0.8.0b3 below; coming from 0.7.0, read their Upgrading notes too.
- The canvas now checks PyPI once a day for a newer wfc and shows it in the version menu beside the title. It sends only the request, with `wfc/<version>` as its user agent, and never installs anything. A beta install is offered betas as well as stable releases; set `[updates] prereleases = true` or `false` in `wf-canvas.toml` to override that, or `[updates] check = false` to turn the check off.

### Added
- A `v<version>` label beside the canvas title opens a menu: Update available with the install command and what the new version changes, What's new and Known issues for the version you have, Report a bug, and links to the docs.
- After an upgrade, What's new opens once by itself and lists every version since the one you last used.
- Report a bug opens a GitHub issue already holding your wfc, OS, Python and Docker versions; nothing is sent until you submit it.
- `wfc init` writes an `[updates]` section into `wf-canvas.toml`.
- History's Descendants view has zoom controls in its lower right: −, +, and Fit, which enlarges the run cards to the width of the view (up to 150%). Ctrl+scroll and the `+`, `-` and `0` keys do the same. Sample names keep their size, and the zoom you choose is remembered in your browser.

### Changed
- A new module's default colour is now the palette colour least like the colours your other modules already have, so the first few modules in a project no longer come out in near-identical pinks. Colours already stored don't change, and you can still pick any colour in the Registry.
- On Windows, when a file wfc is rewriting is briefly held open by another process (a parallel step, the canvas, a virus scanner), wfc waits up to about two seconds before giving up, the same for every file it rewrites.
- The `using-wfc` skill now says that a draft keeps the results of every node from its latest pipeline, and that running it in another pipeline replaces them.

### Fixed
- On Windows, several draft nodes running in parallel (`wfc run-pipeline` with more than one core) no longer fail with `[WinError 5] Access is denied` on the draft's `draft-run.json`, or lose each other's results; every node's results are kept.
- On Windows, steps of a newly registered method version that start together no longer fail with `[WinError 5] Access is denied` writing the version's code stamp.
- A run that never started (refused before it ran, or cancelled because an earlier step failed) no longer shows a duration of decades in History; it reads "✗ Failed" with no time.
- History's Pipelines view no longer cuts off the "Draft · Running" and other draft status pills, or the Stop button of a running pipeline.
- A pipeline that reads an earlier run through a run reference now works when that run's outputs have been archived, which `wfc run-pipeline` and the canvas Run do by default. You no longer need `--no-archive`.
- A reference to a run that was a cache hit now reads the outputs that run reused.
- A reference whose output wfc can no longer read from the cache, the run folder or the remote is refused before anything runs, naming the run to re-run.

### Known issues
Each is on the guide's Known Issues page with its way around, and is planned to be fixed in 0.8.1 unless it says otherwise.
- `wfc check-pipeline` refuses a node with two inputs when its links use `target_slot`.
- A draft can't find a helper listed outside its method folder.
- A draft node with a relative `"folder"` is refused.
- A node left on `"version": "draft"` runs the draft without a warning.
- After a `wfc try` is killed, the next try of that draft is refused as still in progress.
- A pipeline that runs drafts reports `Total runs: 0`.
- `wfc run-pipeline` with uncommitted changes starts, then fails its steps.
- `wfc show-run` can give a path that does not exist for an archived output or a cached run's logs.
- Registering a conda env made with `conda create --clone` fails on Windows and macOS.
- `wfc register-env --dry-run` refuses an env you already have.
- A step that reads several runs through references, made for different samples, runs once per sample; the extra runs are cache hits.
- A step can't combine the outputs of a step that runs once per sample (`… is sample-collapsed …`); planned for 0.9.0.

## [0.8.0b3] — 2026-11-07

### Upgrading
- On Windows, keep your project on a local disk. A project on a network drive (a mapped drive such as `R:` or a `\\server\share` path) now gets a warning from `wfc init`, `wfc doctor` and the canvas before a run, because steps running in Docker see an empty folder there. Put the archive on the share instead (`wfc init --archive <path>`).
- After upgrading, `wfc list-envs` may report things an earlier interrupted run or registration left behind; `wfc prune-envs` clears them.

### Added
- `wfc prune-envs` stops and removes what an interrupted run or registration left behind: run containers (including those of a pipeline whose wfc crashed, or a `wfc try` that is gone), containers that were created and never finished, and env builds left running. It lists them and asks first; `--yes` answers for you and `--dry-run` only lists. It also reports how much space unused env images and Docker's build cache take, without removing them.
- `wfc list-envs` and `wfc doctor` say when there is something for `wfc prune-envs` to clear.
- `wfc register-env` prints each step as it starts and ends, with its time and a heartbeat while a long step runs, and keeps a log under `.wfc/logs/register-env/` that you can send with an issue.
- `wfc register-env --from <packages.lock>` takes the package list wfc saved when it registered an env (`.wfc/captures/<name>/<fingerprint>/packages.lock`), the quick way to give another project the same env.
- Before every run, wfc checks that the project's folders look the same inside a container as on your machine, and stops before any step runs when one comes up empty, naming the folder and the fix. `wfc doctor` shows the check as its `binds` row (whether steps can see the project's folders).
- The guide has a Known Issues page, with a way around each one.
- The `wfc` plugin has a third skill, `converting-an-analysis-to-a-wfc-pipeline`, for handing over a whole analysis (a folder of notebooks and scripts, or one large notebook with several steps). It asks which parts belong in wfc now, proposes a map of the steps, envs, samples and wiring for you to approve, drafts every method and the whole pipeline before anything is registered, compares the results with your original's, and registers only when you say yes. It keeps a record in `wfc-intake/`: `conversion.md` for the whole conversion, one file per env (what differs between your machine and the Linux image) and one per method.

### Changed
- `creating-a-wfc-method` always keeps its intake record, from the first `wfc try`, with the env differences in `wfc-intake/envs/<env>.md` and a comparison with the original script's outputs when you have them. It is for one script or notebook that is one step; a whole analysis goes to the new skill.
- Registering a conda env from Windows or macOS no longer copies the whole env a second time to set its permissions: a small env now registers in a few minutes instead of 30 to 60. The skills and the guide give the new times.
- Ctrl-C while `wfc register-env` reads your env or builds its image stops it with one plain line.
- The skills know the issues below and work around them for you.

### Fixed
- Ctrl-C or a cancel, from the terminal or the canvas, now stops the run's container; it used to keep running until the script ended.
- An interrupted `wfc register-env` no longer leaves its Docker build running.

### Known issues
Each is on the guide's Known Issues page with its way around, and is planned to be fixed in 0.8.1.
- A pipeline that reads an earlier pipeline's runs fails with `MissingInputException` once those runs' outputs are archived.
- A reference to a cached run is refused.
- `wfc check-pipeline` refuses a node with two inputs when its links use `target_slot`.
- A draft can't find a helper listed outside its method folder.
- A draft node with a relative `"folder"` is refused.
- A node left on `"version": "draft"` runs the draft without a warning.
- After a `wfc try` is killed, the next try of that draft is refused as still in progress.
- A pipeline that runs drafts reports `Total runs: 0`.
- `wfc run-pipeline` with uncommitted changes starts, then fails its steps.
- `wfc show-run` can give a path that does not exist for an archived output or a cached run's logs.
- Registering a conda env made with `conda create --clone` fails on Windows and macOS.
- `wfc register-env --dry-run` refuses an env you already have.

## [0.8.0b2] — 2026-11-06

### Upgrading
- `wfc run-pipeline` takes the pipeline file with `--pipeline` only, and its `--wfc-root` option is gone (it was ignored).
- A draft reads its `method.yaml` on every run. A pipeline or `wfc try --params` that sets a parameter the draft no longer declares, gives it a value of the wrong type, or links a slot that is gone is now refused, naming the node and the field, where it used to keep the draft's old contract until ↻ Update.

### Added
- `wfc list-methods`, `wfc list-modules` and `wfc list-samples` list what is registered, beside `wfc list-envs`.
- `wfc show-run --run <id>` shows one run's detail: its method and version, sample, parameters, metrics, outputs and logs; `--log stderr` or `--log stdout` prints the log, so a failed run's error can be read from the command line.
- `wfc check-pipeline --pipeline <file>` gives the verdict the canvas's Validate gives, and the load's, without running anything or needing Docker.
- `wfc run-method <module>.<method> --sample <sample>` runs one registered method on one sample, recorded and cached like any run, with `--params` as JSON, `--name` for the pipeline it saves in `pipelines/`, and `--save <path>` to save it elsewhere.
- `wfc delete-draft <module>.<method>` removes a method's draft (wfc's record of it, its draft run and results, never the method folder), or with `--outputs-only` only its draft run. It prints what it removes and asks first; pass `--yes` in a script.
- `--json` on `wfc runs`, `show-run`, the `list-*` commands, `check-pipeline`, `share`, `verify` and `doctor`.
- The demo has three modules in three colours, 400-cell samples and a KDE figure.
- The `wfc` plugin's skills cover the new commands, fix what would make a rerun give different files (an unset seed, a file that stores when it was made) and say why, answer questions about how wfc works, and keep an intake record of each registered version in `wfc-intake/<module>.<method>.md` when you want one.

### Changed
- A refused `wfc try` leaves the previous draft run in place.
- A pipeline the loader refuses prints one `ERROR:` line naming the node and the field, in place of a Python traceback.
- `wfc --help` lists the commands a user runs and calls the program `wfc`; each command's `--help` keeps its description; output reads correctly in Git Bash on Windows, with context lines printed before the error they belong to.
- `wfc share` lists what a collaborator needs to run your methods (the git remote, the registry login and base, unpushed images, versions that cannot run) and says that runs, samples and outputs stay in your local `wfc.db`, pointing to `wfc export-run` for handing over a run. Its archive row is gone; `wfc doctor` still checks the archive.
- `wfc try`'s export hint no longer suggests `--dest .`, and `wfc export --path --all` names draft and recorded outputs by slot alike.
- Registration warns about a declared parameter the script never reads.
- The user guide is reorganised into step-by-step task pages, with tutorials for drafting a method and for working with an AI agent.

### Fixed
- `wfc share` with no git remote says there is none, instead of "the git remote is not on GitHub".
- The guide's footer names the version it documents, and a pre-release's guide gives its install command with the version (`pip install workflow-canvas==0.8.0b2`).
- On macOS, opening several previews of a folder output at once no longer fails some of them.

## [0.8.0b1] — 2026-11-05

### Upgrading
- Column declarations in `method.yaml` are now output options. `columns:` on an output becomes `options:`, and `strict:` inside it becomes `fixed:`. `columns:` on an input is removed: declare `options:` on the upstream method's output instead. `column_of_input: <input>` on a parameter becomes `options_from: <input>`, and `new_column` is removed with no replacement. `wfc register-method` refuses the old forms, naming what to write instead. Method versions registered earlier keep running.
- wfc now requires `wfc-client` 0.3.0. With it installed in an env, `ctx.input("<input>")` returns one path for an input that takes one file, a list for an input declared `multiple: true`, and `None` for an optional input with nothing connected (it used to return an empty list). Scripts that write `ctx.input("data")[0]` or loop over the result keep working, and the step log notes once that the `[0]` is not needed; other list operations, such as `len()`, need `multiple: true` on the input. An env built with an older `wfc-client` still returns lists: to drop `[0]` from your scripts, install `wfc-client` 0.3.0 in the env and run `wfc register-env <name> --force`.
- A pipeline that sends more than one file into an input without `multiple: true`, such as an Input Selector bundling several samples into it, is refused before it runs, naming the node and the input, in the canvas and from `wfc run-pipeline`. Add `multiple: true` to that input in `method.yaml` and run `wfc register-method` again.
- wfc no longer installs pandas, numpy or pyarrow. If you use them in the Python environment wfc is installed in, install them there yourself. Env images are not affected.
- In an existing demo project, run `wfc demo --force` to get this version's demo, whose methods read their inputs without `[0]` and whose plot step picks its column with the options picker.

### Added
- `wfc try <method-dir> --module <module> --sample <sample>` runs a method folder, registered or not, in its env's container, on a sample or, with `--parent-run-id`, on other runs' outputs, with `--params` as for `wfc run-step`. Nothing is registered or recorded: no run, cache entry or archive entry is added. The folder becomes the module's draft of that method, its outputs stay until the draft runs again, and the command ends with a `wfc export` line for each output.
- A draft step is named by a draft string, `draft:<module>.<method>/<node>@<sample>`, which `wfc export --run` and `--parent-run-id` take in place of a run ID. `wfc runs` lists each draft step that still exists, with its draft string in the RUN column. A draft string missing a part is refused with the full form shown.
- `wfc jupyter --method <dir> --module <module>` and `wfc shell --method <dir> --module <module>` start the session in the env the method's `method.yaml` names, with the inputs, parameters and run folder a step of that method gets, so `RunContext()` works inside it. Both take `--sample`, `--params` and `--parent-run-id`.
- Drafts in the canvas. **+ Draft from folder…** on the Registry's Methods tab makes a method folder a module's draft, of the next version of a method the module has or of a new method, listed under **DRAFT**. A draft's panel shows the **Registration check** (each check ✓ or ✗, with nothing written), **Update** to read a changed `method.yaml` again, **Register as v<N>**, and a **Draft run** tab with its last run's outputs, **⤓ Download zip** and **Delete outputs**. In the Builder, drag a draft from the palette's Drafts group or pick `draft` as a node's version; the canvas shows **Draft mode** while a pipeline holds a draft.
- A draft node runs as a draft, and so does every step downstream of it. Draft-mode steps always run and never read or fill the cache; steps upstream of a draft can still be cache hits. Only a draft's latest results are kept, and History shows its steps marked **DRAFT**. Their outputs can be downloaded but not exported as a rerun bundle. Registering the method records its future runs.
- A method's output can declare `options:` (`fixed` names, names built `from_params`, and glob `patterns`), the names it offers downstream: column names, gene names, sample labels. A string parameter with `options_from: <input>` (or a list of inputs) gets a picker in the Inspector, with one section per wired upstream step, a filter as you type, a tick on the option that matches the value, and a **Built from** link to the upstream parameter a name was built from. Free text is always accepted, and wfc checks nothing against the options.
- The run detail panel's Artifacts tab groups outputs under headers you can collapse, gives every image a preview on demand (**show all** / **hide all**), and shortens long names in the middle, with the full name on hover. Clicking a file opens a viewer over the canvas for images (zoom, **1:1**, **Fit**, **Full screen**), tables (first 100 rows, **Delimiter**, **Header row**), JSON (a tree, or **Raw**), text (line numbers, **Wrap**) and PDFs, stepping through a folder's files with ‹ and › or the arrow keys. TIFF, 16-bit and large images are converted for the screen, with a line saying how the copy differs from the file.
- New section `[previews]` in `.wfc/wf-canvas.toml`: `memory_mb` (default 1024) caps the memory image previews use at once, and `cache_mb` (default 500) the disk saved previews take in `.wfc/cache/previews/`. An image too large for `memory_mb` shows "Too large to preview" with the value that would let it show. `wfc cache prune` empties the preview folder.
- Drag the run detail panel's left edge to widen it, between 360 and 720 pixels; double-click the edge to set it back.
- A module's colour can be changed in the Registry's **COLOUR** picker and is shown the same in the Builder, Registry and History. It is kept in `.wfc/registry/modules.json` and committed, so every clone sees the same colours. Colours the canvas uses for run status cannot be chosen.
- `wfc push-env --registry <base>` naming another base than the project's asks to switch the project to it, then changes and commits `[registry] url`. `wfc push-env --all` then pushes every image recorded at the old base to the new one, pulling an image no longer on this machine from the old base by its digest first. Cached results stay reusable.
- `wfc share` has an archive row, saying whether the archive is configured and reachable from this machine; it waits up to 10 seconds and the other rows still print. With no git remote, its packages row links each package's settings page, where you give a recipient access under **Manage access**, and names the `read:packages` login the recipient needs.
- `wfc --version` prints the installed version.
- A `wfc` plugin for AI agents in Claude Code and Codex, with two skills: `using-wfc`, for working with wfc (its model, its commands, setting up a project), and `creating-a-wfc-method`, which brings a script into wfc as a method: it tries the method with `wfc try` and as a draft first, registers it only when you agree, and writes up what changed between your machine and the Linux container. Both note a suspected wfc bug at the end of a task and file an issue only when you agree. In Claude Code, run `/plugin marketplace add ddpoe/workflow-canvas`, then `/plugin install wfc@workflow-canvas`. In Codex, run `codex plugin marketplace add ddpoe/workflow-canvas`, then `codex plugin add wfc@workflow-canvas`.
- A tutorial, Drafting a Method, takes a method folder through `wfc try` and a draft in the canvas to registration.

### Changed
- The canvas follows one colour standard: a module's colour is the only fill, a node's or card's run status is shown on its border, and every view uses the same module colour.
- A failed step shows one error box in the Inspector and at the top of the run detail panel, on every tab: **This step failed**, the error cut to two lines (its full text on hover), and **See output**, which opens the log. The Overview tab no longer repeats the error. The Output tabs mark a failed run ✗, start a finished log at its first line, follow a running step's newest line, and have **Show more** for a taller box and **Copy** for the lines shown. A failed Descendants card in History reads "✗ Failed after <duration>" and opens the run on its Output tab.
- A method's prints reach its step log as they happen, without `flush=True`, and the Inspector's Output tab follows them while the step runs.
- `ctx.input` asked for an input the method does not declare fails, listing the declared inputs, and `ctx.save_artifact` with an undeclared output name writes a warning to the step log listing the declared outputs.
- Pipeline load no longer compares the columns declared by connected steps.
- wfc commits as you when git has your name and email, and as `wfc <wfc@wfc>` otherwise, for `wfc init` and every registration commit.
- With no terminal (a script or CI job) and no `--yes`, `wfc delete-env`, `wfc cache prune` and `wfc demo --remove` change nothing and say to pass `--yes`, as the other confirming commands do. `wfc delete-env` takes `--yes`; `--force` does the same.
- The Registry's Envs tab says that envs are registered from the command line and gives `wfc register-env --help` to copy, also when no env is registered.
- The wheel ships only the `wfc` package, the built canvas and the demo assets, and is 2.9 MB.
- Your First Pipeline starts from a conda env, checks the project with `wfc doctor` before registering anything, and writes the `method.yaml` before the script. Write an R Method and Registering an Environment cover an R env captured from conda.

### Fixed
- A parameter bound to a pipeline variable with 🔗 in the Inspector is saved with its node as `{"$var": <name>}`, so it reaches Run and Export after the Inspector shows another node, and shows bound when its node is opened again. It used to be dropped, and the method ran with its declared default.
- A conda env registered from Windows or macOS is solved for Linux from the channels its packages came from. A conda-forge env used to be refused with "no linux-64 build … in defaults".
- A pixi env with R and no Python, registered from its lock file, builds; it used to fail with `exit code: 127`. A pixi env for R no longer needs `python` and `pip`, unless you capture an installed env with `pixi:<project>:<env>`.
- On Windows, a confirming command run with stdin from `NUL` refuses and names `--yes` instead of reading the empty input as "no".
- Inside `wfc exec`, `wfc shell` and `wfc jupyter`, `python` is the env's own interpreter, the one its methods run under. It used to be the base image's Python for a uv env.
- A results file whose output entry is not one path, or whose metric is not one value, fails its step with a message naming the file and the field. It used to fail as "failed (orphaned run)" with no reason.

## [0.7.0] — 2026-10-27

### Upgrading
- wfc keeps everything it owns under `.wfc/`. Registered methods live in `.wfc/registry/methods/<module>/<name>/` (committed), restored samples in `.wfc/workspace/samples/` and run archives in `.wfc/runs/` (both ignored). Projects, methods, samples and runs recorded in the old layout (`methods/`, `data/samples/`, `.runs/`) are refused: re-register methods with `wfc register-method` and samples with `wfc register-sample`, then re-run.
- Re-register each environment with `wfc register-env <name> --force` (`wfc demo --force` for the demo environment). Until you do, commands that read your environments stop and list the ones that need it. Every step recomputes once after upgrading; existing runs and their results are kept.
- `.wfc/envs.json` is now version 3. A version-2 file, from an earlier wfc, is refused until you run `wfc register-env <name> --force` for each env. Method versions registered before this release are refused at run time until you run `wfc register-method` for each one you want to run.
- Outputs recorded before this release and not yet archived are checked against the size and modification time wfc recorded for them.
- The demo environment is now `wfc-demo-env` (it was `__demo__env`). `wfc demo` refuses a demo made by an older wfc ("made by an older wfc; run `wfc demo --force`"), and `wfc doctor` warns about it. After upgrading, run `wfc demo --force` in each demo project: it removes the old demo, its runs included (cached outputs stay), and builds it again for this version.
- `wfc init` now makes git ignore the database's temporary files (`.wfc/wfc.db-*`), which SQLite keeps while a write is open, such as the push worker's during a run. In an existing project, run `wfc init` again so git ignores them; until you do, `git status` can show `.wfc/wfc.db-journal` while a run is writing.
- An environment whose name a registry cannot hold (a registry repository name is lower-case letters and digits joined by `.`, `_`, `__` or `-`) still runs on this machine but cannot be pushed. To push it, register its image again under a name that fits (`wfc register-env <new-name> ...`, then `env: <new-name>` in its methods' `method.yaml` and `wfc register-method`). If nothing needs it any more, remove it with `wfc delete-env <env>`, which refuses while a method version still records it and names those versions.

### Added
- Env images are pushed to your project's registry and pulled back by digest. Once `[registry] url` is set, `wfc register-env` pushes the image before it records it (`--no-push` keeps it on this machine), and `wfc push-env <name>` or `wfc push-env --all` pushes images that are still local. The first `wfc push-env` proposes `ghcr.io/<owner>/<repo>` from your GitHub remote and saves it after you confirm; `--registry <base>` sets another. Pushing changes no env's identity and no cached result.
- `wfc share` lists what a collaborator would be missing (git remote, registry login, registry base, unpushed images, packages not connected to the repository, method versions that cannot run), with the command that fixes each. `wfc doctor` prints an Env images table that warns about the registry and about versions that cannot run, and the Canvas Registry's Envs table shows where each env's image is. The new Share a Project guide covers the setup.
- `wfc list-envs` has a REGISTRY column and `wfc show-env` ends with registry lines, saying where each env's image is in the words of the canvas Registry chip (`pushed`, `not pushed`, `no registry`, `cannot push`, `missing`, `unknown`, `own registry`), with the command that fixes it. Neither asks the registry.
- What each environment installed is now committed to your project, under `.wfc/captures/<env>/<fingerprint>/`: the package list, the Dockerfile, the image's details, and, for a conda env registered on Windows or macOS, your original capture. Every clone can see what an env contained, and the Registry's package view reads it from there.
- Register a conda environment from Windows or macOS with `wfc register-env <name> conda:<env>`: wfc builds it for Linux with the versions you had installed, warns that it solved for linux-64 and says where to see what the image installed, and refuses a package with no Linux build, naming it.
- `wfc register-env <name> --backend uv --from <project>` registers a uv project, with `--group` and `--extra`.
- New setting `[integrity] inputs` in `.wfc/wf-canvas.toml`: `"stat-then-hash"` (the default) or `"hash"`. Under `stat-then-hash`, wfc compares a file's size and timestamps with what it recorded and re-hashes the file when they differ; when a step finishes, wfc records its outputs' sizes and timestamps. Under `hash`, wfc hashes each output when its step finishes, and every read of something with a recorded hash re-hashes it; an output that finished under `stat-then-hash` has no such hash, so until it is archived it is checked against its recorded sizes and timestamps under either setting. Changing the setting changes no cache key, so cached results are reused as before. Any other value is refused. The timestamps include the file's change time, which every write moves, so the default detects an edit that keeps a file's size and restores its modification time on Linux, macOS and Windows (NTFS or ReFS). A FAT32 or exFAT drive keeps no change time: there the default compares size, modification time and the file's index only, and `hash` is the setting that detects such an edit.
- `wfc verify` re-hashes every restored sample, cache entry, checkout and stored blob, and each output not yet archived that has a recorded hash (an output without one is checked against its recorded sizes and timestamps), lists each one that is not what wfc recorded, grouped by kind, and exits non-zero. Missing items are not listed, except a cache entry that was never pushed, which is listed as lost. `wfc verify --repair` restores a changed sample copy, rebuilds a changed checkout and fetches a changed cache entry again when it was pushed, then lists what it could not repair: a changed output (run its step again), a changed cache entry that was never pushed, a lost cache entry, and a checkout it cannot rebuild. `--json` prints the report as JSON.
- History's Artifacts tab lists an output that changed after its run wrote it under "Unavailable", with "changed after the run wrote it; run the step again" and no download link.
- `wfc export-run --run <id> --out bundle.zip` writes runs, and every run above them, as a zip that anyone with Python 3.11 and Docker can rerun with `python rerun.py`, without wfc. It reruns each step in its image, hashes each output and reports `same` or `DIFFERENT`, naming the first difference. `--with-outputs` adds the original output files so the receiver can compare them; `--with-image` saves each step's image in the zip. The plan is printed first, every reason a bundle cannot be complete is listed with nothing written, and a step whose image was never pushed is asked about unless `--with-image` is given (`--yes` answers). Runs recorded before this release cannot be exported; the plan names them.
- `README.md` in a bundle explains what `DIFFERENT` means and what to check, and the guide gains "Share runs as a bundle anyone can rerun" and "Writing outputs that rerun the same".
- History's **Export run** (a run's detail panel) and **Export runs** (select mode) download the same bundle, with **Include outputs** and **Include images** options and the plan shown before anything downloads.
- The guide gains a Pipeline Document reference (every key a pipeline file takes, with fan-in, variants and variables), a Method Script Contract reference (what wfc hands a script in any language and what it reads back), and "Write an R Method".
- `wfc runs` lists every run with its run ID, pipeline, node, method and version (`__demo__.__demo__plot v1`), sample and status; `wfc runs --pipeline <id>` lists one pipeline's runs and `wfc runs --method <module>.<method>` one method's runs (`__demo__.__demo__plot`).

### Changed
- A parameter a node leaves unset now reaches the method at the default its `method.yaml` declares, in `ctx.params` and `WFC_PARAMS`, and the run records it. Leaving a parameter unset and writing its default give the same cache key. A `default` of `null` declares no default, so that parameter reaches the method only when set; a required parameter with a usable default needs no value. If your script applies its own fallback for a parameter, you can drop it and read the declared value.
- `wfc run-pipeline` prints a `[run_pipeline] node '<id>' (<module>/<method>) runs declared defaults: name=<value>, ...` line for each node or variant that runs any declared default.
- `wfc register-method` refuses a `method.yaml` whose `default` breaks the parameter's own `type` or `constraints`, naming the parameter.
- A pipeline document key wfc does not read is refused with the keys allowed where it sits, so a hand-written pipeline file can be corrected without guessing.
- `wfc export` takes named flags: `--run`, `--slot` and `--dest` replace the positional run, slot and destination. The flags can come in any order. A run alone still lists its outputs; an unknown run is refused. Scripts that call `wfc export 412 counts results/` become `wfc export --run 412 --slot counts --dest results/`.
- An output whose extended attributes changed (a macOS Finder tag or quarantine flag, for example) while its contents did not is archived instead of being reported as changed after its run wrote it.
- A cache entry whose record is malformed is refused by every command that reads it, with the step to run again, instead of failing partway through.
- wfc no longer rebuilds a missing image when you run. A missing image is pulled by its recorded digest and checked against the recorded content; when it cannot be pulled, the run is refused before anything starts, naming the command that recreates the env and `wfc register-method`.
- With a registry set, `wfc register-env` refuses an env name the registry cannot hold before it builds anything, and `wfc push-env` lists such an env as `cannot push`, pushes the others and exits 1. The Canvas Envs table shows **cannot push** with the reason.
- `wfc demo` never pushes its image, even with a registry set; it says the image stays on this machine and names `wfc push-env wfc-demo-env`. To share the demo, push it and run `wfc share`, as the demo tutorial shows.
- When `gh` is logged in without a packages scope, `wfc share` says so in its packages row and names `gh auth refresh --hostname github.com --scopes write:packages` (`read:packages` if you only pull), instead of saying a collaborator cannot pull the packages.
- wfc gives up on a Docker query that does not answer and says Docker is not answering. Builds, pulls and pushes are not timed out.
- Registration commits exactly the code it checked. A file git would leave out of the commit (an ignored helper, an `export-ignore` attribute, a line-ending filter) is refused at registration, naming the file and why, and nothing is committed. Your git index is no longer touched: anything you staged stays staged.
- A shell script with Windows (CRLF) line endings is refused at registration, with the fix. Module and method names follow the env-name rule (letters, digits, `_` and `-`).
- Registering unchanged content after its commit was removed from history records a new commit instead of refusing.
- Running pipelines and registering methods at the same time is safe. Two steps that would compute the same result run it once; the other waits and reuses it. A crash or failed write leaves no half-recorded run or registration, and an output wfc cannot record fails its run. A step left running by a killed process no longer blocks its result: once it stops responding, the next step to need that result marks it failed and runs it.
- A sample or result takes the space of one copy: restored samples, archived outputs and checkouts are read-only views of the cache (reflink or hardlink where the filesystem allows), an archived output leaves its run folder (its logs stay), and the end of a pipeline, succeeded, failed or cancelled, removes the samples it restored unless another running pipeline is reading them. `wfc doctor` says when views fall back to copies.
- **Inputs are read-only to methods.** Write results to the step's output folder, and open input files in read mode. A method that saves over its input now fails at the save; before, the save seemed to work and wfc silently put the recorded bytes back at the next restore. The folder holding an input is read-only too, so a tool that writes beside its input also fails: a reader that writes an index or memo file next to the input (Bio-Formats' memo files, for example); a SQLite database in WAL mode (open it with `?mode=ro&immutable=1`, or copy it into the step's working folder first); a file opened for update, such as HDF5 or `h5ad` in `r+` or `a` mode, or a zarr store being appended to (open it read-only and write a new output).
- A pinned method version runs with its own image's interpreter, even after its env is re-registered with another backend.
- `wfc delete-env` refuses while any method version uses the env, with or without `--force`, and otherwise removes the env and its captures in one commit, leaving your tree clean. A failed `wfc register-env` leaves your project as it was.
- `wfc init` creates only `.wfc/` and `.gitignore` (plus the DVC files); it no longer creates `modules/`, `methods/`, `data/` or `.runs/`.
- A run executes exactly the registered code. `wfc register-method` copies your method into the project from any directory, commits only that copy, records the method version with that commit, and lists any files in the source directory it did not copy. Editing your source changes nothing until you register again. A registered copy changed outside wfc is refused at run time, and the next `wfc register-method` restores it, shows what was discarded and stops.
- Re-registering code you registered before reuses that method version and its cache entries, and the version's recorded commit becomes the newer registration commit (which holds the same code). A run points at its method version, so the commit shown for an older run can be that later commit.
- You can register same-named methods in different modules. `wfc lookup_run` requires `--module`. Pipeline nodes are always named by their document id.
- The Canvas registry shows the registered copy of a method, its validate check fails a copy a run would refuse (with the same reason), and registering from the Canvas lists the files that were not copied.
- An environment is now identified by what its image contains (its layers, environment variables, user and working directory), not by its name, tag, labels or where it is stored. Renaming, re-tagging or re-pushing an unchanged image keeps its cached results.
- Cache keys now record the version of the rule that built them, so a future change to what a key covers never reuses results computed under the old rule.
- Before a step reads a restored sample, an output not yet archived, a cache entry or a checkout, wfc checks it against what it recorded. A sample edited in the workspace is restored from the cache before the step reads it, with a warning naming the sample.
- An output that changed after its run wrote it counts as missing: a step that reads it is refused, naming the file and the run; the archive pass does not archive it; and the next launch runs its step again. Under the default setting this includes an output whose timestamps changed while its bytes did not.
- A run's outputs are read-only from the end of their step. Directory samples are restored read-only, like file samples.
- A cache entry or checkout whose bytes changed is fetched again from the remote when it was pushed, and refused, naming the run, when it was not. A changed cache entry is never pushed. wfc checks every copy it makes into the cache, a checkout or the sample workspace against the recorded hash before using it.
- A step refuses a `run_id.txt` that names a run other than the wired step's completed run for this sample and pipeline, and refuses an input wired from another step whose `run_id.txt` is missing, optional inputs included. Inputs fed by a sample selector are not affected.

### Removed
- `wfc run-step --script` and the pipeline document's `script` key.
- The `GET /api/registry/envs/blob/{md5}` route. The Registry reads an env's package list from `.wfc/captures/`.

### Fixed
- The Canvas Registry's package list for a pixi env shows that env's own Linux packages, conda and PyPI alike. It used to list the PyPI packages of every environment in the `pixi.lock` and no conda packages.
- A conda env whose capture includes pip-installed packages now builds; `wfc register-env` used to fail with `pip: command not found`.
- On Windows, `wfc demo` and `wfc register-method` work in a deeply nested project folder; they used to fail with `Filename too long` once a path passed 260 characters. `wfc init` also sets `core.longpaths` in the repository it creates, so your own git commands work there too.
- In an existing project with no git repository, `wfc init` now lists the repository it will create before asking, instead of saying the project is already current and creating one anyway.

## [0.6.1] — 2026-09-30

### Upgrading
- Workflow Canvas now requires Python 3.12. Python 3.11 is no longer supported.

### Added
- API reference in the docs: the CLI Reference now lists every command's arguments straight from the parser, and a new Python API page documents `wfc-client` (`method`, `run`, `RunContext`).
- `CONTRIBUTING.md` (development setup, tests, docs build) and a Code of Conduct.
- Continuous integration on every push: tests on Linux, Windows and macOS for Python 3.12, `wfc-client` on Python 3.9 and 3.13, linting (ruff), type checking (mypy), the docs build and the Canvas front-end tests.
- Both packages ship type information (`py.typed`).
- A local env whose Docker image was deleted is rebuilt once from the build context `wfc register-env` saved, before a pipeline, a standalone `wfc run-step`, or `wfc shell`/`exec`/`jupyter` uses it. If the context is gone or no longer matches the recorded env, wfc stops and names the command that recreates it (`wfc register-env <name> --force`, or `wfc demo --force` for the demo env).

### Changed
- Requires `wfc-client` 0.2.0, which narrates its run with `axiom-annotations` markers (its one dependency). The demo image installs the same version.
- `wfc <command> --help` describes each flag more fully, including defaults and accepted values.
- `wfc register-env --backend byo` records a registry image by its registry digest, and an `@sha256:` pin you supply is checked against that digest.

### Fixed
- Envs registered with `wfc register-env` now run on classic Docker Engine (for example Docker on a Linux server), not only on Docker Desktop.
- A stopped Docker daemon is reported as Docker not running, instead of as a missing env image. `wfc run-pipeline` checks Docker before starting, as `register-env` and `run-step` do.
- `wfc register-env` reports argument errors and an already-registered name before checking for Docker.
- A directory output's checkout that contains a symlink is rebuilt, so no link is ever served.
- `wfc export <run> --all <dir>` no longer fails with "unrecognized arguments" on early Python 3.12 releases (such as Ubuntu 24.04's 3.12.3).
- `wfc register-env` no longer fails partway through `docker build` for a conda env captured on Windows or macOS. A conda capture lists the exact package files for your computer's platform, and images run Linux, so registration now stops before building, names the platform, and prints the commands that produce a Linux package list (`conda env export --from-history`, then `conda-lock -f environment.yml -p linux-64 --kind explicit`, then `wfc register-env <name> --backend conda --from conda-linux-64.lock`). `conda-lock` is a separate tool; install it in its own environment (`conda create -n conda-lock -c conda-forge conda-lock`), not the one wfc runs in. Capturing on Linux or WSL, or using a pixi env, also works.
- `wfc register-env` no longer fails partway through `docker build` for a conda env captured on Windows or macOS. A conda capture lists the exact package files for your computer's platform, and images run Linux, so registration now stops before building, names the platform, and prints the commands that produce a Linux package list (`conda env export --from-history`, then `conda-lock -f environment.yml -p linux-64 --kind explicit`, then `wfc register-env <name> --backend conda --from conda-linux-64.lock`). `conda-lock` is a separate tool; install it in its own environment (`conda create -n conda-lock -c conda-forge conda-lock`), not the one wfc runs in. Capturing on Linux or WSL, or using a pixi env, also works.
- A `pixi.lock` whose environment has no `linux-64` packages (a pixi project created on Windows or macOS lists only that platform by default) now stops before building and prints `pixi workspace platform add linux-64`, instead of failing inside `docker build`.

## [0.6.0] — 2026-09-29

### Upgrading
- Every existing cache entry misses once and recomputes: cache keys now include which input slot each upstream output or sample feeds, the module-qualified method, and the method's declared contract. There is no conversion.
- Runs recorded before this release have no output slot records and are treated as malformed: they are never reused from the cache, and reading their outputs fails naming the run to re-run. Re-run those steps and re-select the new run in any Run Reference node.
- Samples registered without a content hash, and directory samples registered before this release, are refused at pipeline start and on restore. Re-register them; runs over a directory sample recompute once.
- `--parent-run-id` entries must name the input slot (`input:output:run` or `input:run`); the bare run-id form is refused. `wfc check_cache` now requires `--module`.
- Runs recorded before this release carry no canvas node id and no sample-read records: the canvas shows no node state for them, History shows no "reads" lines, and opening their lineage uses the old wiring until they are re-run. The new database columns are added automatically on startup.
- The demo's methods are now named `__demo__preprocess`, `__demo__filter_cells`, and so on.
- HTTP API clients: see Removed for the retired routes and the dropped `steps` map.

### Added
- Methods can now be written in R (`.R`/`.r`) or bash (`.sh`) as well as Python: registration discovers the script by extension, snapshots it, and the code fingerprint covers it, so editing an R or bash script correctly re-runs the step instead of serving a stale cached result. Existing Python methods are unaffected — identical fingerprints, no cache invalidation.
- Optional `script:` key in `method.yaml` names the method's script explicitly (useful when the file isn't `<method>.<ext>`, or when a directory holds more than one candidate — ambiguous directories now fail registration with the candidate list instead of guessing). The `--script` flag on `wfc register-method` takes precedence over the key.
- Optional `helpers:` list in `method.yaml` declares the method's exact code set — the main script plus listed helper files, which may live elsewhere in the project (`../shared/utils.R`). Declared helpers are snapshotted and fingerprinted with the method, so editing one re-runs the step; with `helpers:` present, an undeclared script in the method directory fails registration loudly rather than silently escaping the cache key.
- `wfc register-env --interpreter` as the documented name for the interpreter-path flag (`--python` remains accepted; passing both is an error). R environments built through the conda/pixi backends need it, e.g. `--interpreter /opt/conda/bin/Rscript`.
- `wfc register-env` checks a pixi lock before building: the env name must match an environment defined in the lock (the error lists the environments the lock actually has — most pixi projects define only `default`), and a lock written by a newer pixi than the build tool bundled with this release is rejected with both versions named. Previously either mistake surfaced as a cryptic pixi error partway through `docker build`.
- `wfc register-sample --manifest sample.yaml` attaches a description to a sample (the only allowed key is `description`); the Canvas register form accepts one too. The sample detail shows the description and, for a directory sample, its file count. A description never affects a sample's identity or any cache key.
- Optional install extras for DVC remote plugins: `workflow-canvas[s3]`, `[ssh]`, `[gcs]`, `[azure]`, and `[remotes]` for all four. A local remote needs none of them.
- Runs Preview cache status: after Lock All, each row says whether it will be reused from the local cache, reused from the remote, re-run because the step changed, re-run because an upstream re-runs, or blocked (with the reason); a cached row links to its source run. Backed by `POST /api/wfc/cache-status`.
- Lock summary: Lock All and Run open a summary listing every unlocked row and every parameter that will run with its default, and ask you to confirm. A row that fails to commit is named instead of leaving Run hanging.
- `wfc init --yes`. In an existing project, `wfc init` lists what it would change and asks before applying anything; with no way to confirm, it exits without changing anything.
- `WFC_GIT_COMMIT_TIMEOUT` sets how many seconds wfc's `git commit` may run (default 300); other git calls are limited to 60 seconds. A hung git call (slow hook, credential prompt) is stopped and reported, and nothing is left staged.
- Every run records the samples it read, with slot, sample name and content hash. The History run detail panel lists them under the parent chips, one "reads *sample* → *slot*" line each.
- `--parent-run-id input:output:run` names which output of a parent feeds which input; repeat the flag once per entry.
- `wfc run-pipeline` checks at start that every sample's content is in the local cache or has been pushed, and refuses before launch otherwise. `wfc doctor` and `wfc init`'s health table gain a samples probe.

### Changed
- The leading dot on a slot `type` in `method.yaml` is now optional: `type: csv` and `type: .csv` are both accepted and normalise to the same contract. The Canvas shows slot types without the dot (`csv`, `tar.gz`) in node chips and the inspector's inputs/outputs lists.
- Resolving a multi-output parent without slot information (a manual `wfc run-step --parent-run-id` invocation, or a legacy pipeline link with no `source_slot`) now fails with an error naming the available outputs, instead of silently picking the first one. Single-output parents resolve exactly as before.
- Wiring two different outputs of the same node into one input slot is now rejected before the run starts, with an error naming both competing source slots — previously it silently delivered the first output twice.
- Outputs are found by slot, not file name: a method can save a declared output under any file name and a downstream step wired to that slot still receives it. `wfc export <run> <slot>` takes a slot name, and when two outputs share a file name `wfc export --all` and the Files list put each under its slot's folder. A run that saves two outputs to the same file fails naming both.
- Run Reference nodes name a run, and each link names the output (`source_slot`, optional when the run has one output). `output_slot`/`output_path` on the node are ignored and file-path references are no longer supported. An invalid reference fails the pipeline load naming the node.
- Directory samples and directory step outputs are stored in DVC's own directory format, so they push, pull and restore identically on another machine, and a file shared by two directories is stored once. A directory counts as local only when all its files are in the cache. A directory containing a symlink, two names differing only by case, or no files is refused, naming the path.
- `wfc register-sample --source` caches the content and leaves the source where it is. `wfc export --path` prints a directory output's read-only local copy inside the project.
- Each queued upload to the remote is pushed and recorded on its own, so one failed push no longer blocks the rest.
- `wfc init` sets up DVC before its first commit, commits everything it creates, and ignores `.snakemake/`, `.dvc/cache/` and `.wfc/build/`. The generated `wf-canvas.toml` holds only `[dvc]`, and an explicit `--archive` is no longer lost.
- `register-method`, `register-module` and `register-env` commit exactly the files they wrote and nothing else you had staged; a refused registration leaves nothing behind.
- Every command finds the project root from any subdirectory.
- The Canvas is installed by default: `fastapi`, `uvicorn` and `psutil` moved from the optional `api` group to the main dependencies.
- `wfc run-pipeline` prepares pipelines the same way the Canvas does, and ends a failed pipeline with one `ERROR:` line and exit code 1 instead of a traceback.
- If the database can't be reached, a pipeline launch stops before anything starts, with one message naming the database (password masked).
- Registration refuses slot names containing `:`, `=` or whitespace, and a method name another module already holds (previously it silently overwrote that module's scripts).
- The claim refuses, before any run row is written, an input that resolves to no registered sample or run, a required input slot nothing feeds, an unnamed link to an upstream with several outputs, a missing or empty sample directory, and a referenced run whose output cannot be found. Refusals distinguish an unwired slot ("nothing feeds") from a wired slot wfc failed to deliver (reported as a wfc defect). A fan-in bundle beside a run reference is refused at pipeline load.
- The Descendants tree draws a run with several parents under each of them, with an "N parents" marker; selecting one copy highlights all of them.
- In History, "→ Descendants" opens the Descendants view scoped to that run instead of a separate panel.
- The Inspector shows ages the same way History does ("3h ago", or a short date after a week).
- A run whose environment was deleted after its method was registered fails naming the unregistered environment and pointing at `wfc register-env`, instead of "Unknown env backend".
- Error messages, CLI help, the default config's comments and the Canvas confirm dialog no longer mention internal development cycles or planned versions.

### Removed
- The optional `[registry]` block in `.wfc/wf-canvas.toml`. `wfc` never used its value (registry push is deferred), and a `[registry]` block left in an existing config is now ignored.
- The `register-env` legacy input mode (`--backend pixi|conda` alone, reading source files from the project root). Use `--from <lock> --backend pixi|conda` or a live-env spec (`pixi:<proj>:<env>`, `conda:<env>`); the bare invocation now errors with that guidance. The deprecated `--pixi-env`/`--conda-env` flags are gone, and `--dry-run` now pairs with `--from` instead of the legacy mode.
- HTTP routes `GET /api/wfc/lineage/{run_id}` and `GET /api/wfc/tree/{run_id}` (the runs payload carries this information), and six unused routes: `POST /api/workflow/save`, `GET /api/wfc/experiments`, `POST /api/wfc/export-csvs`, `POST /api/wfc/preview-csvs`, `GET /api/project/status`, `POST /api/envs`.
- The unused per-method `steps` map in the pipeline status response; per-node state stays under the node-state map.
- The `[database] url` key in `wf-canvas.toml`, which was never read.
- The `wfc.snakemake_gen` module: import `generate_snakefile` from `wfc.orchestration` and `run_pipeline`/`load_pipeline_from_path` from `wfc.execution`.

### Fixed
- Pixi-backend `register-env` builds failed before the first layer ran: the pinned base images pointed at digests that exist in no registry, the generated Dockerfile ran `pixi install` from a directory without the copied `pixi.toml`, and the recorded interpreter path named a directory pixi never creates. Builds now use verified base digests (pixi 0.66.0), install from `/opt`, and record the real interpreter path (`/opt/.pixi/envs/<name>/bin/python`). The conda backend shared the nonexistent base digest and is fixed by the same repin; an integration test now verifies both pinned digests resolve and that a generated pixi image builds and runs end-to-end.
- Conda-backend environments without pip (e.g. R-only conda-forge envs) failed at image build: the generated Dockerfile now skips the pip layers when there is nothing to freeze, and live capture (`wfc register-env conda:<env>`) no longer requires a python binary in the environment.
- Conda-backend `register-env` builds failed at the final permissions step: the generated Dockerfile ran `chmod` on `/opt/conda` as the base image's non-root user, which does not own that directory (`chmod: changing permissions of '/opt/conda': Operation not permitted`). The permissions step now runs as root and then hands the build back to the base's default user, leaving the image's runtime user unchanged.
- `wfc register-method` reports script-discovery problems (missing or misnamed script files) as clean error messages instead of tracebacks.
- Environments built through the pixi/conda backends recorded a container reference (`<name>@sha256:<hex>`) that `wfc register-method` rejects, so a freshly built env could not be attached to any method. Builds now tag the local image under the `local/` namespace and record the accepted digest-pinned form `docker://local/<name>@sha256:<hex>`; `docker run` still resolves it against the locally built image. Envs registered before this fix need re-registering (`register-env --force`) to be usable with `register-method`.
- Any pipeline starting with an input-selector node — the standard shape for CLI and Canvas submissions — crashed `wfc run-step` with `KeyError: 'method'`, because the by-method-name node lookup assumed every node carries a `method` key. Non-method nodes (input selectors, run references) are now skipped in that lookup.
- Multi-output pipeline nodes: a consumer wired to a specific output slot now receives that output. `run_step` previously routed every consumer to the parent's first-recorded output regardless of which output slot the link named, silently delivering wrong data (e.g. a directory where a config file was expected) and making distinct-outputs-to-distinct-consumers pipelines impossible to express. The fix applies to live runs and to cache-hit re-runs that resolve through audit rows.
- The Canvas Artifacts tab was still empty for cache-hit runs: the export command followed the run's cache source, but the Canvas history provider never did — a cached run's record owns no outputs of its own, so the Artifacts tab, inline image preview, and Canvas export bundle all came back empty unless you hunted down the original run. The provider now follows the cache source the same way `wfc export` does, so cached runs list, preview, and export their artifacts by their own id.
- `wfc run-pipeline` never recorded cancelled runs. The pipeline-end walk that writes a `cancelled` Run row for each step skipped downstream of a failure reads the frozen pipeline document under `.runs/pipelines/<id>/`, and only Canvas submissions created that file — so after a CLI `--keep-going` run with a failed step, the skipped downstream steps left no trace in history. CLI runs now freeze the executed pipeline document the same way Canvas submissions do, and skipped steps get `cancelled` rows pointing at the failed upstream run.
- Two Canvas nodes running the same method now each show their own status, run ids, outputs, log, error and cache source. Previously both showed the pair's combined runs, and a failure beside a success read `mixed` on both. Cancellation after a failure follows the node each run belongs to, and renaming a run in History no longer changes what a later pipeline cancels.
- A step refused before it ran was invisible: the Canvas stayed "running", History counted no failure and downstream steps were silently skipped. The refused node now shows as failed with its message, and its descendants show as cancelled, with the Inspector banner naming the failed node instead of `?`.
- A method node wired to both a per-sample input selector and an upstream output or run reference (e.g. a raw image plus a mask) ran its upstream and then failed. The sample now reaches the method, is restored before the step runs, and is part of its cache key.
- Opening a run's lineage in the Canvas wired every edge to the upstream's first output and sample edges to the default `data` slot, so Lock All refused steps until edges were redrawn by hand. Edges now connect to the output and input slot the run actually used, root steps reading the same sample share one input selector, and the opened pipeline runs as-is and reuses its results. Opened lineages are laid out left to right by depth instead of at random overlapping positions.
- A node whose run was a cache hit now shows a `cached` badge instead of looking like one that ran.
- Lock All and Run no longer refuse because of parameter rows from a node you already moved away from in the Inspector.
- A method dropped from the sidebar now behaves like a loaded one: blank required parameters are caught before submit, the version chip survives save and reload, and system nodes keep their names across reloads. Deleting a node by any route clears the selection, and one undo restores it.
- The Lineages view shows a row for every re-run, including one where every step was a cache hit. The pipeline summary counts a cache-hit re-run as cached.
- Run Reference nodes showed every output as `csv`; they now show slot names with their real types.
- A step whose result was only on the remote was recomputed; it is now reused and pulled.
- Re-registering a method, module or environment left uncommitted changes that blocked the next run ("dirty repository").
- Runs launched from an unactivated environment (`wfc` not on PATH) were recorded as failed even when every job succeeded.
- For S3, SSH, GCS and Azure remotes, reachability is now actually checked through DVC, and a failure names the remote; a fresh S3 prefix with nothing pushed yet counts as reachable. After `dvc remote modify` or `dvc remote default`, wfc no longer reports "no remotes configured", and re-running `wfc init` no longer writes a duplicate remote section.
- A project moved to a new folder restores samples into its new location. A duplicate sample name is refused before anything is written to the cache. When a sample folder held more than one entry, a step could receive the wrong one.
- A step that failed before it started (e.g. its input could not be set up) showed "orphaned run"; it now shows the real error.
- `wfc cache prune --all --include-local --force` kept every unpushed entry while reporting "Pruned N item(s)"; it now prunes them.
- In sweep and override variants, a blank optional parameter is left out instead of being sent as `None`.
- The Canvas artifact-member route refuses paths that point outside the output (`..`, absolute or drive paths, backslashes, encoded traversal).
- A failed background run no longer raises an error in the server thread when its job entry disappears as the run ends.

## [0.5.0] — 2026-07-19

### Added
- `wfc demo`: one command populates an initialised project with a complete, runnable demo — a five-method pipeline (`preprocess → filter_cells → label`, branching into `summarize` and a per-sample `plot` figure) over three bundled samples, registered through the genuine registration path with its own container env — then opens the Canvas with the pipeline pre-wired. Requires `wfc init` first. `wfc demo --remove` tears down exactly what the demo added (entities, runs, files) and nothing else; cached output bytes remain until `wfc cache prune`.
- Inline image preview in the run detail Artifacts tab: browser-renderable image artifacts (png, jpg, jpeg, gif, webp, svg) show a thumbnail that opens a full-size lightbox on click. Other artifact types are unchanged.
- Descendants tab in the Canvas History view, now the default: per-sample trees of executed runs nested by lineage. Cache hits and filter-hidden runs are omitted from the tree, with their children promoted to the nearest visible ancestor; the filter bar gains collapse-all / expand-all controls. The view switcher is reordered Descendants | Lineages | Pipelines.
- Cached-run marking in the Lineages view: run cards that were served from cache get an amber border and a CACHED pill, and the status summary gains a cached count. Child run rows in the Pipelines view get the same pill.
- Archive tracking in the Canvas toolbar: a badge shows how many completed runs still have unarchived cached outputs (e.g. after an interrupted run), turns into a live progress indicator with a per-run popover while archiving, and offers an "Archive now" action. Backed by new server endpoints (`GET /api/wfc/archive-status`, `POST /api/wfc/cache/archive`); archiving now commits each run's outputs as they land instead of in one batch at the end.

### Changed
- Registered env images no longer need workflow-canvas installed. `wfc run-step` now executes the method script directly under the env's interpreter instead of dispatching through `python -m wfc exec-method` — a plain analysis env (e.g., a cellpose conda env) registered with `wfc register-env` now runs pipeline steps as documented.
- `register-env` records each env's Python interpreter path in `.wfc/envs.json` (computed for pixi/conda backends; BYO defaults to `python` with a registration-time `--python` override). Envs registered before this change keep working via per-backend defaults — no re-registration needed.
- The `wfc demo` image no longer installs workflow-canvas — it now contains only what the demo methods use (wfc-client and matplotlib), making the first demo build smaller and faster.
- The `__demo__` name prefix is now reserved: `wfc register-module`, `register-method`, `register-sample`, `register-env`, and the Canvas Registry tab refuse names beginning with `__demo__` so that `wfc demo --remove` can safely identify demo-owned entries.
- `wfc seed` no longer inserts demo rows; it exits with a pointer to `wfc demo`. The old command produced a project that could not run (its rows bypassed env registration and contracts).
- History filter dropdowns now cascade: selecting a module narrows the Methods dropdown to that module's methods, and the Samples dropdown narrows to samples with runs matching the module/method filters. Selections that fall outside the narrowed lists are cleared automatically, so a filter can never stay active invisibly.
- Archive locations are now plain directory paths (`~/.wfc/archives/<project>`, `/data/wfc-archive`) or DVC remote URLs (`s3://...`); `wfc init` refuses `file://` values, unrecognized schemes, and remote schemes whose DVC plugin is not installed, each with an actionable message — interactively it re-prompts instead of failing. `wfc doctor` now validates the archive configuration through DVC itself, so a location DVC would reject at first push is caught at doctor time.
- Environment image builds show live progress on a TTY — a single status line with the current build step and elapsed time — instead of blocking silently until done. A failed build reports the last 40 lines of build output.
- The Lineages view hides fully-cached paths by default — a path whose every node was a cache hit duplicates the executed path it was cloned from. A count line shows how many were hidden and toggles them back; partially cached paths remain visible with the CACHED marking.
- Nested tables in the Canvas Registry tab use fixed shared column widths.

### Removed
- The internal `exec-method` CLI verb. A missing method script now fails on the host with a clear error before any container starts.

### Fixed
- The conda image recipe's permissions step targeted `/opt/conda/envs/<name>`, a directory that does not exist in the built image (micromamba installs into the `base` env at `/opt/conda`), failing every conda-backend `register-env` build. The chmod now targets the real env tree.
- Running with parallel jobs on Windows could crash the pipeline when two steps produced the same cached file at once: the losing writer's rename onto the winner's read-only file raised a permission error. Concurrent writers now deduplicate — same content hash means same bytes, and the first writer wins.
- Run records for registered container environments stored a hash of the environment fingerprint instead of the fingerprint itself, so the recorded value didn't match the manifest in `.wfc/envs.json`. Runs now record the manifest fingerprint directly.
- On Windows, `wfc init` wrote the default archive as a `file://C:/...` URL — a form DVC's config schema rejects — so every push from a fresh project failed even though init reported success.
- History-tab requests could intermittently return empty lists — most visibly a "No methods loaded" Methods dropdown despite registered methods — because the Canvas server cleared its in-memory run/module/method registries in place at the start of every reload while parallel requests were still reading them. A reload now builds the new registries aside and swaps them in atomically, so concurrent reads always see a complete snapshot.
- In a mixed run where upstream steps were cache hits but a downstream step re-executed (e.g. after a parameter change), the downstream step received an empty input list and crashed: cache-hit records own no output rows, so input resolution silently dropped the slot. Cached inputs now resolve through the original run's outputs, and a step whose parent input fails to resolve errors loudly instead of proceeding with nothing.
- `wfc export` and the Canvas Artifacts tab failed when pointed at a cache-hit run for the same reason — the run record owns no outputs of its own. Both now follow the run's cache source, so cached runs export and preview by their own id.
- Pipeline cards in the Pipelines view were titled with the first child run's method prefix, so two different submissions of same-shaped pipelines showed identical labels (two "preprocess" cards for two demo runs). Cards now show the name the pipeline was submitted with, falling back to the short pipeline id.

## [0.4.0] — 2026-07-17

### Added

- `wfc export` command for copying run outputs out of the results cache to a destination directory, with a matching artifact-export surface in Canvas.
- `wfc init` setup wizard for creating a new project and `wfc doctor` for diagnosing a broken setup (Docker, environments, project layout).
- Run-readiness gate in Canvas: the Run button checks the project can actually execute before dispatching, instead of failing mid-run.
- Packages panel in the Canvas environment registry showing the installed package contents of each environment (replaces the snapshot/diff view).
- `workflow-canvas` as the primary CLI command; `wfc` remains as a short alias.

### Changed

- Execution is container-only: every step runs in a Docker container declared via `env: container:<name>`. Host execution is no longer supported.
- Task-side helpers used inside containers (`load_input`, `save_artifact`, …) moved to the separate `wfc-client` package, published independently on PyPI.
- An output slot's type is now used directly as its file extension; the internal type-to-extension mapping table is gone, so any extension works in `method.yaml` without registration.
- Workflow authoring markers now come from `axiom-annotations` (`from axiom_annotations import workflow, task, Step, AutoStep`); the bundled `dflow` module is removed.
- The results cache is marked read-only after a step completes, so task code or manual edits can't silently corrupt provenance; use `wfc export` to take copies out.
- User documentation restructured into guide and reference tracks and published on Read the Docs.

### Fixed

- Running a pipeline from Canvas failed to resolve container environments because the `container:` prefix wasn't stripped before the manifest lookup.
- Canvas now shows downstream nodes as cancelled when an upstream step fails, instead of leaving them pending.
- The Output tab settles correctly for fast-completing runs that produce no console output.
- Numeric parameter types are handled correctly in the variables panel and value lists.
- Windows robustness: case-insensitive path comparisons and UTF-8 decoding of subprocess output.

### Removed

- Host (non-container) execution, including the `inherit` Docker backend.
- The deprecated generated `wfc/agent_docs` tree.

### Internal

- Provenance correctness test suite: cache-key sensitivity matrix, cache-integrity invariants, and tightened end-to-end tests.
- Canvas run-history reads converted to the SQLModel ORM with schema backfill for older project databases.

## [0.3.0] — 2026-06-23

First release under the Workflow Canvas name: `workflow-canvas` on PyPI with the `wfc` CLI, BSD-3-Clause licensed. Earlier `pm` releases (0.1.x–0.2.x) predate this changelog.
