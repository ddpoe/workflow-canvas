"""``wfc mcp`` over real stdio: stdout carries the protocol and nothing else (case 8).

The in-memory client never touches stdio, so this test starts ``wfc mcp`` as
the process an agent starts, speaks JSON-RPC to it line by line and reads
every line it writes to stdout. It also shows that the SDK's OpenTelemetry
middleware, left on with no OpenTelemetry SDK configured, writes nothing.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from axiom_annotations import workflow

from tests.mcp.harness import free_port
from wfc import layout

#: How long one answer may take, seconds (the first includes the start-up).
ANSWER_SECONDS = 60


class StdioPeer:
    """The agent's side of one ``wfc mcp`` process: send a line, read the answer.

    Args:
        process: The started process, its stdin and stdout pipes.
    """

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self.lines: list[bytes] = []
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.append(line)
            self._queue.put(line)
        self._queue.put(None)

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
        self.process.stdin.flush()

    def answer(self, request_id: int) -> dict:
        """The response to *request_id* (any other message read on the way is kept)."""
        while True:
            line = self._queue.get(timeout=ANSWER_SECONDS)
            assert line is not None, "wfc mcp closed stdout before answering"
            message = json.loads(line)
            if message.get("id") == request_id:
                return message

    def close(self) -> int:
        """Close stdin, as an agent does at the end, and wait for the process to exit."""
        self.process.stdin.close()
        code = self.process.wait(timeout=ANSWER_SECONDS)
        self._reader.join(timeout=ANSWER_SECONDS)
        return code


def _call(peer: StdioPeer, request_id: int, name: str, arguments: dict) -> dict:
    peer.send({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
               "params": {"name": name, "arguments": arguments}})
    return peer.answer(request_id)["result"]


@workflow(purpose="A whole wfc mcp session over real stdio writes nothing but protocol "
                  "messages to stdout, and logs its calls to stderr and mcp.log (case 8)")
def test_a_stdio_session_writes_only_protocol_messages_to_stdout(tmp_project, tmp_path):
    root = Path(tmp_project)
    env = {**os.environ, "WFC_CANVAS_URL": f"http://127.0.0.1:{free_port()}"}
    stderr_path = tmp_path / "stderr.txt"
    with open(stderr_path, "wb") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", "wfc", "mcp", "--project-root", str(root)],
            cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr)
        peer = StdioPeer(process)
        try:
            peer.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "stdio-test", "version": "0"}}})
            assert peer.answer(1)["result"]["serverInfo"]["name"] == "wfc"
            peer.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            peer.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = {tool["name"] for tool in peer.answer(2)["result"]["tools"]}
            assert {"info", "start_canvas", "guide"} <= names

            down = _call(peer, 3, "info", {})
            guide = _call(peer, 4, "guide", {})
            unknown = _call(peer, 5, "info", {"bogus": 1})
        finally:
            code = peer.close()

    assert code == 0
    assert down["isError"] and "start_canvas" in down["content"][0]["text"]
    assert not guide["isError"] and "- start_canvas:" in guide["content"][0]["text"]
    assert unknown["isError"]
    assert "unknown argument 'bogus'" in unknown["content"][0]["text"]

    assert peer.lines
    for line in peer.lines:
        message = json.loads(line)
        assert message.get("jsonrpc") == "2.0", line

    for log_text in (stderr_path.read_text(encoding="utf-8", errors="replace"),
                     layout.mcp_log_path(root).read_text(encoding="utf-8")):
        lines = log_text.splitlines()
        assert any("pid=" in line and line.endswith("call info start") for line in lines)
        assert any("call info error status=- in " in line for line in lines)
