The Builder is the canvas's pipeline editor. The user may be working in it, so read it before you change it.

1. **Read.** `builder` returns the pipeline open in the Builder as a document, what the user has selected, and the Builder's stamp, a short fingerprint of the document with node positions left out.
2. **Change the document.** Edit the document `builder` returned; don't start a new one when the user is changing their pipeline. A node runs a method (`module`, `method`, `params`); a link joins an output (`source`, `source_slot`) to an input (`target`, `target_slot`). Read a method's inputs, outputs and parameters with `method`.
3. **Positions.** Never invent coordinates, and send back unchanged every `position` you read. Leave `position` out on a node you add: the canvas places it beside the node that feeds it. The Builder keeps its own position for every node it already has.
4. **Check.** `check` gives the verdict `draw` and a run would give, each refusal naming its node. Fix what it names, and check again. Add `predict_cache` to see which steps would reuse a cached result.
5. **Draw.** `draw` takes the whole document and the stamp you read, and replaces the Builder's pipeline. It runs the same check first, and a document the check refuses never reaches the Builder. Drawing with no stamp works only on an empty Builder. `reopen_lineage` draws a run's or a pipeline's lineage the same way.
6. **The user decides.** Unless the user set the canvas to load agent drawings without asking, it shows a bar: "an agent drew a pipeline: Load / Dismiss". When the user changed the Builder since your read, the bar warns that your pipeline will overwrite their changes. `draw`'s result says what the user chose and attaches the Builder's document as it is now; when they changed it, read it again before you draw. Ctrl+Z in the canvas undoes a draw.

**Lineage.** `return_lineage` takes a run id or a pipeline id and returns the document that made it: for a run, every earlier step spelled out; for a pipeline, the document as drawn, run references kept. `reopen_lineage` opens it in the Builder.

**Drafts in the Builder.** To try a method folder that is not registered yet, add it as a draft (`draft_add`), then pin a node to it with `"version": "draft"` and `run` the pipeline. That node and every step downstream of it run as a draft: they always run, and nothing they make is recorded or cached. `draft_run` reads the latest draft run.

**Running.** `run` runs the document you give it and returns the pipeline id at once. Watch it with `status` and `logs`; `cancel` stops it. Drawing over a running pipeline is allowed: the pipeline keeps running.
