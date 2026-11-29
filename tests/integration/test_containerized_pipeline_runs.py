"""Tier 3 integration test: two-node container pipeline (WFC_INPUT_PATHS handoff).

Builds on the single-node smoke test by exercising:
  - cross-container artifact handoff via bind-mount round-trip
  - WFC_INPUT_PATHS host->/work path translation end-to-end
  - --user $UID:$GID propagation across multiple containerized invocations

Two methods registered via the production registration helper
(:func:`tests.fixtures.conftest.register_test_method`):

  producer: writes "payload-v1" to WFC_RUN_DIR/output.txt
  consumer: reads WFC_INPUT_PATHS["data"], asserts the path exists inside the
            container, writes <payload>-consumed to WFC_RUN_DIR/transformed.txt

Driver: ONE ``python -m wfc run-pipeline`` subprocess invocation. Snakemake
orchestrates the producer->consumer DAG end-to-end through production code
(Snakefile generation, dependency resolution, and WFC_INPUT_PATHS materialization
for the consumer step). This deliberately differs from the single-node
smoke test's driver (``wfc run-step``): that test isolates container-exec;
this test proves the Snakemake-on-top-of-containers path works.

The single-node smoke test only exercises WFC_RUN_DIR translation (empty
inputs); this test exercises the WFC_INPUT_PATHS host->/work translation.
"""
from __future__ import annotations

from wfc import layout
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import requires_docker
from tests.integration.conftest import environ_with_home, turn_update_check_off
from tests.fixtures.conftest import (
    register_sample_row,
    register_test_method,
    sample_source_dir,
)
from wfc.canvas.models import PipelineInput, PipelineLink, PipelineNode
from wfc.canvas.submission import _enrich_pipeline


pytestmark = [pytest.mark.integration, requires_docker]


# The ``minimal_image`` session-scoped fixture is defined in
# ``tests/integration/conftest.py`` and is auto-injected here by pytest.


def _materialize_project(tmp_path: Path, image_digest: str, monkeypatch) -> Path:
    """Create a tmp wfc project with a two-node linear container pipeline.

    Both producer and consumer are registered via the production code path
    (:func:`register_test_method`) so the DB rows and on-disk state mirror
    what a real ``wfc register`` invocation would produce.
    """
    proj = tmp_path / "proj"
    proj.mkdir()

    # Initialize as a git repo BEFORE registering methods. run-pipeline reads
    # git SHAs during Snakefile generation, so committed state is required.
    subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "wfc@wfc"],
        cwd=proj, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "wfc"],
        cwd=proj, check=True, capture_output=True,
    )
    # Force consistent line-ending handling so the in-container `git status`
    # doesn't see CRLF/LF drift as "uncommitted changes" when the host is
    # Windows and the container is Linux. .gitattributes must be committed
    # before any other files are added.
    (proj / ".gitattributes").write_text("* -text\n")
    subprocess.run(
        ["git", "config", "core.autocrlf", "false"],
        cwd=proj, check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "config", "core.fileMode", "false"],
        cwd=proj, check=True, capture_output=True,
    )

    monkeypatch.setenv("WFC_PROJECT_ROOT", str(proj))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{proj / '.wfc' / 'wfc.db'}")

    # Container env manifest. Digest-pinned. Written BEFORE
    # registration so check_method_env can find the entry during register_method.
    wfc_dir = proj / ".wfc"
    wfc_dir.mkdir(exist_ok=True)
    from tests.fixtures.conftest import write_env_record
    # byo attach of the locally built image (raw docker build, no pixi/conda
    # source); the image has the interpreter on PATH.
    write_env_record(proj, "smoke-env", image="local/wfc-test-minimal",
                     digest=image_digest)

    # Producer: writes "payload-v1" to WFC_RUN_DIR/output.txt.
    # Optional `trigger` input slot satisfies register_method's "every method
    # must declare at least one input" invariant; the pipeline JSON below
    # links nothing to `trigger`, so WFC_INPUT_PATHS for the producer is "{}"
    # at run time.
    producer_dir = sample_source_dir(proj) / "_methods" / "producer"
    producer_dir.mkdir(parents=True)
    (producer_dir / "producer.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "\n"
        "def main():\n"
        "    run_dir = Path(os.environ['WFC_RUN_DIR'])\n"
        "    (run_dir / 'output.txt').write_text('payload-v1')\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    )
    (producer_dir / "method.yaml").write_text(
        "inputs:\n"
        "  trigger:\n"
        "    type: .txt\n"
        "    required: false\n"
        "outputs:\n"
        "  output:\n"
        "    type: .txt\n"
        "    required: true\n"
        "params: {}\n"
        "executor: local\n"
        "env: smoke-env\n"
    )

    # Consumer: reads WFC_INPUT_PATHS["data"], asserts it exists inside the
    # container, writes derived payload to WFC_RUN_DIR/transformed.txt.
    consumer_dir = sample_source_dir(proj) / "_methods" / "consumer"
    consumer_dir.mkdir(parents=True)
    (consumer_dir / "consumer.py").write_text(
        "import json\n"
        "import os\n"
        "from pathlib import Path\n"
        "\n"
        "def main():\n"
        "    slot_paths = json.loads(os.environ['WFC_INPUT_PATHS'])\n"
        "    data_entry = slot_paths['data']\n"
        "    # entry may be str or list[str]; normalize to single path.\n"
        "    if isinstance(data_entry, list):\n"
        "        data_path = data_entry[0]\n"
        "    else:\n"
        "        data_path = data_entry\n"
        "    p = Path(data_path)\n"
        "    assert p.exists(), f'WFC_INPUT_PATHS[\"data\"] does not exist: {p}'\n"
        "    payload = p.read_text()\n"
        "    run_dir = Path(os.environ['WFC_RUN_DIR'])\n"
        "    (run_dir / 'transformed.txt').write_text(payload + '-consumed')\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    )
    (consumer_dir / "method.yaml").write_text(
        "inputs:\n"
        "  data:\n"
        "    type: .txt\n"
        "    required: true\n"
        "outputs:\n"
        "  transformed:\n"
        "    type: .txt\n"
        "    required: true\n"
        "params: {}\n"
        "executor: local\n"
        "env: smoke-env\n"
    )

    # Register both methods via the production code path.
    register_test_method(
        project_dir=proj,
        module_name="pipe",
        method_dir=producer_dir,
        method_name="producer",
    )
    register_test_method(
        project_dir=proj,
        module_name="pipe",
        method_dir=consumer_dir,
        method_name="consumer",
    )

    # Sample data: a placeholder file under .wfc/workspace/samples/s1/. Producer is a
    # method-node root, so run-step's root-input-required invariant requires an upstream
    # input_selector with sample data on disk. The producer itself doesn't
    # read this file (its WFC_INPUT_PATHS["trigger"] is unused).
    source_dir = sample_source_dir(proj) / "s1"
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "trigger.txt").write_text("trigger")
    register_sample_row(proj, "s1", source_dir / "trigger.txt")
    # No restore here on purpose: this runs a real pipeline, whose
    # restore_sample rule is what materializes .wfc/workspace/samples/s1/trigger.txt.

    # Pipeline: input_selector -> producer (p1) -> consumer (c1).
    # Route the canvas-shaped PipelineInput through the SERVER ``_enrich_pipeline``
    # path (the real GUI /run export) instead of hand-building the engine JSON.
    # This exercises the seam the canvas exposes: node env, script_path, and
    # slot_outputs are all derived from the registered method contracts in the
    # DB -- so the method.yaml ``env: smoke-env`` flows through
    # verbatim and must resolve at run-step container dispatch end-to-end.
    pipeline_input = PipelineInput(
        name="seam",
        nodes=[
            PipelineNode(id="sel", type="input_selector", samples=["s1"]),
            PipelineNode(id="p1", type="method", method="producer", module="pipe"),
            PipelineNode(id="c1", type="method", method="consumer", module="pipe"),
        ],
        links=[
            PipelineLink(source="sel", target="p1", targetHandle="trigger"),
            PipelineLink(
                source="p1", target="c1", sourceHandle="output", targetHandle="data"
            ),
        ],
        samples=["s1"],
    )
    enriched = _enrich_pipeline(pipeline_input)
    pj = proj / "pipeline.json"
    pj.write_text(json.dumps(enriched))

    # The run-pipeline subprocess below would start wfc's update check.
    turn_update_check_off(proj)

    # Final commit so the working tree is clean and run-pipeline sees a
    # committed state (Snakefile generation records git SHAs).
    subprocess.run(["git", "add", "."], cwd=proj, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "init"],
        cwd=proj, check=True, capture_output=True,
    )

    return proj


def test_two_node_container_pipeline_propagates_input_paths(
    tmp_path: Path, minimal_image: str, monkeypatch, subprocess_home: Path
) -> None:
    """End-to-end: wfc run-pipeline orchestrates producer->consumer via Snakemake;
    each step dispatches into its own container; consumer reads producer's
    output through WFC_INPUT_PATHS (host->/work translated) via the bind-mount
    round-trip.

    Driver is ONE ``wfc run-pipeline`` invocation — Snakemake handles DAG
    resolution and input-path materialization through production code, so
    this test proves the multi-step containerized path works end-to-end and
    not just two manually-orchestrated run-step calls.
    """
    proj = _materialize_project(tmp_path, minimal_image, monkeypatch)

    env = environ_with_home(subprocess_home)
    env["WFC_PROJECT_ROOT"] = str(proj)
    env["DATABASE_URL"] = f"sqlite:///{proj / '.wfc' / 'wfc.db'}"
    env.pop("PYTHONPATH", None)

    result = subprocess.run(
        [
            sys.executable, "-m", "wfc", "run-pipeline",
            "--pipeline", str(proj / "pipeline.json"),
            "--project-root", str(proj),
            "--no-archive",
            "--cores", "1",
        ],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )

    assert result.returncode == 0, (
        f"wfc run-pipeline failed (rc={result.returncode})\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )

    # Producer's output.txt should materialize under .wfc/runs/.
    producer_outputs = list((layout.artifact_store(proj)).rglob("output.txt"))
    assert producer_outputs, (
        f"output.txt not found under {layout.artifact_store(proj)}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    assert producer_outputs[0].read_text() == "payload-v1", (
        f"Unexpected producer output contents: "
        f"{producer_outputs[0].read_text()!r}"
    )

    # Consumer's transformed.txt should materialize and carry the derived
    # payload — proves WFC_INPUT_PATHS was translated correctly and the
    # consumer container could read the producer's output via the bind mount.
    consumer_outputs = list((layout.artifact_store(proj)).rglob("transformed.txt"))
    assert consumer_outputs, (
        f"transformed.txt not found under {layout.artifact_store(proj)}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    assert consumer_outputs[0].read_text() == "payload-v1-consumed", (
        f"Unexpected consumer output contents: "
        f"{consumer_outputs[0].read_text()!r}"
    )

    # Run dirs must be distinct — each step gets its own run directory.
    assert producer_outputs[0].parent != consumer_outputs[0].parent, (
        f"Producer and consumer share a run dir: "
        f"{producer_outputs[0].parent}"
    )

    # On Linux, both files should be owned by the host user (proves
    # --user $UID:$GID flowed through both container invocations). Skip on
    # Windows/macOS where Docker Desktop's VM rewrites ownership.
    if sys.platform.startswith("linux"):
        for output in (producer_outputs[0], consumer_outputs[0]):
            st = os.stat(output)
            assert st.st_uid == os.getuid(), (
                f"Expected file owner UID={os.getuid()}, got {st.st_uid} on "
                f"{output}. docker --user flag did not propagate correctly."
            )
