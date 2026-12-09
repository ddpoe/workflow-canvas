# Changelog

Notable changes to wfc-client. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Releases before 0.3.1 are described in the Workflow Canvas changelog.

## [0.4.0b1] — 2026-12-04

A beta, released with the Workflow Canvas beta that adds the session read service; 0.4.0 follows with Workflow Canvas's final release.

### Added

- `wfc_client.connect()`: open a wfc project and read its samples, run outputs, methods and drafts by name, as read-only paths. In a `wfc jupyter`, `wfc shell` or `wfc exec` session it reads the project through the session; on your computer it reads the project's records directly, read-only; inside a recorded pipeline step it is refused, because a step gets its data through its declared inputs. It uses only the Python standard library.
- `wfc_client.Project`, `Sample`, `Run`, `Method`, `Draft` and `DraftStep`, the objects `connect()` returns, and `wfc_client.ReaderError`, raised when something cannot be read. A sample or output that is not on this machine is refused naming the `wfc cache pull` command that brings it.

## [0.3.1] — 2026-11-09

### Added

- `wfc_client.__version__`: the package's version, as a string (`"0.3.1"`).
- `wfc_client.InputPath`: the class of what `ctx.input("<input>")` returns for an input that takes one file. It is a `pathlib.Path` that also answers `[0]` and iterates once, so you can name it in type hints and `isinstance` checks. The old private name `wfc_client.context._SinglePath` still works and refers to the same class.
