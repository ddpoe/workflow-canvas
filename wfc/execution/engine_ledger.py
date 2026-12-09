"""The ledger of engine starts: which engines wfc started in a project.

One file in the project's wfc state (Layout's ``engine_starts_path``). Every
engine wfc starts gets an entry: the pipeline it was started for, the engine
process's identity (pid and creation time) and where that process runs. The
ledger has one job: for a pipeline the engine's lock names, say whether its
engine ran here and is gone. The lock itself says which pipeline it is of;
an entry never explains a lock that does not name its pipeline.

**Where a process runs** is a mark of five values: the machine's own id, its
name, its operating system, on Linux the id of the process table the process
lives in (its pid namespace), and the boot time (:func:`where_this_runs`).
Two machines differ by id and name; a Linux subsystem differs from its
Windows host by operating system; two Linux subsystems of one host, and a
container beside its host, differ by process table. An entry's mark reads
from here or from elsewhere against this process's
(:meth:`RunsWhere.written`). A process table says nothing about a process
that runs elsewhere, so such an entry is never judged from here. The boot
time decides only where no machine id can be read: a system works it out
from its clock and its uptime, so it reads differently after the clock is
corrected, with no restart. Two machines that carry one machine id, one
name and one process-table id cannot be told apart, and an entry of one
reads as this machine's own: two machines cloned from one image that kept
the id and the name, both on Windows or both in the first process table of
a Linux machine; or two containers on two hosts, made from one image that
carries its machine id, given one host name, whose process tables happen to
have the same id (such an id is unique only within one kernel).

**Whether an entry's engine lives** is the release's question
(:mod:`wfc.execution.recovery`), asked of the process table: a live process
has the recorded pid, and either its creation time is the recorded one or
the time between boot and creation is. A system that works a creation time
out from its boot time moves both together when its clock is corrected; the
time between them stays.

The ledger is read and written only while the project-wide engine-start lock
is held; the functions here take no lock of their own. Every write reads
what is on disk, changes it and writes it back whole. The engine-start lock
excludes writers in one process table only: two process tables over one
project can overwrite each other's write, and an entry so lost makes its
pipeline's lock read as one wfc has no record of, which is left alone. A
missing, unreadable or damaged ledger reads as no entries.
"""
from __future__ import annotations

import json
import os
import platform
import socket
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from .. import layout
from ..storage import replace_file
from ..storage.lock_file import ProcessIdentity, process_identity

#: Seconds two readings of one machine's boot time may differ by and still
#: name the same boot: a platform derives it from the clock and the uptime,
#: so two readings differ by a second or so.
BOOT_TOLERANCE_SECONDS = 5.0


class Written(Enum):
    """Where an entry was written, read against the mark of this process."""

    #: Where this process runs, in this boot or an earlier one: its engine
    #: is judged by the process table. No process outlives a restart, so an
    #: engine of an earlier boot reads as gone unless a live process here
    #: has its pid and its creation time, or its time between boot and
    #: creation.
    HERE = "here"
    #: Anywhere else: nothing here can say whether its engine is alive.
    ELSEWHERE = "elsewhere"


@dataclass(frozen=True)
class RunsWhere:
    """Where a process runs.

    Attributes:
        machine: The machine's name, as the process sees it.
        system: The operating system's name (``Windows``, ``Linux``, ...).
        booted: The machine's boot time, seconds since the epoch.
        machine_id: The machine's own id, kept across its restarts; None
            when the system has none this module reads, or it cannot be
            read or is empty.
        pid_namespace: On Linux, the id of the process table the process
            lives in; None elsewhere.
    """

    machine: str
    system: str
    booted: float
    machine_id: str | None = None
    pid_namespace: str | None = None

    def written(self, here: RunsWhere) -> Written:
        """How a mark an entry carries reads against the mark of a process.

        Args:
            here: The mark of the process that reads the entry.

        Returns:
            ``HERE`` when the machine name, the operating system and the
            process table's id are equal (or neither mark has a process
            table's id), and either both marks carry the same machine id,
            whatever the boot times read, or neither carries one and the boot
            times agree within :data:`BOOT_TOLERANCE_SECONDS`: the first
            process table of a Linux machine can carry the same id on every
            machine, so its id alone does not say which machine.
            ``ELSEWHERE`` for anything else: another name, system, process
            table or machine id, or a machine id on one mark only. Another
            process table of the same machine is elsewhere whatever the boot
            times read.
        """
        if self.machine != here.machine or self.system != here.system:
            return Written.ELSEWHERE
        if self.pid_namespace != here.pid_namespace:
            return Written.ELSEWHERE
        if self.machine_id is not None and here.machine_id is not None:
            if self.machine_id == here.machine_id:
                return Written.HERE
            return Written.ELSEWHERE
        if self.machine_id is not None or here.machine_id is not None:
            return Written.ELSEWHERE
        if abs(self.booted - here.booted) <= BOOT_TOLERANCE_SECONDS:
            return Written.HERE
        return Written.ELSEWHERE

    def to_json(self) -> dict[str, Any]:
        """The mark as the ledger stores it."""
        return {"machine_id": self.machine_id, "machine": self.machine,
                "system": self.system, "pid_namespace": self.pid_namespace,
                "booted": self.booted}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> RunsWhere:
        """Read a mark the ledger stored.

        Args:
            data: ``{"machine_id": str | None, "machine": str, "system": str,
                "pid_namespace": str | None, "booted": float}``; a mark
                stored without a machine id or a process table's id reads as
                having none.

        Returns:
            The mark.
        """
        return cls(machine=str(data["machine"]), system=str(data["system"]),
                   booted=float(data["booted"]),
                   machine_id=_text_or_none(data.get("machine_id")),
                   pid_namespace=_text_or_none(data.get("pid_namespace")))


def _text_or_none(value: object) -> str | None:
    """A non-empty string, stripped; None for anything else."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _machine_id() -> str | None:
    """This machine's own id, as its operating system keeps it.

    Returns:
        On Windows the machine GUID of the registry; on Linux the content of
        ``/etc/machine-id``; None on any other system, and when the id
        cannot be read or is empty.
    """
    system = platform.system()
    try:
        # ``sys.platform`` rather than ``system``: the type checker reads it,
        # and ``winreg`` exists on Windows alone.
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                    0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                return _text_or_none(winreg.QueryValueEx(key, "MachineGuid")[0])
        if system == "Linux":
            return _text_or_none(
                Path("/etc/machine-id").read_text(encoding="utf-8"))
    except (OSError, ValueError, ImportError):
        return None
    return None


def _pid_namespace() -> str | None:
    """The id of the process table this process lives in.

    Returns:
        On Linux the process's pid namespace as the kernel names it
        (``pid:[<number>]``); None on any other system, where a machine has
        one process table, and when it cannot be read.
    """
    if platform.system() != "Linux":
        return None
    try:
        return _text_or_none(os.readlink("/proc/self/ns/pid"))
    except OSError:
        return None


def where_this_runs() -> RunsWhere:
    """The mark of where this process runs.

    Returns:
        This machine's own id and name, its operating system, the id of the
        process table this process lives in, and the boot time.
    """
    import psutil

    return RunsWhere(machine=socket.gethostname(), system=platform.system(),
                     booted=float(psutil.boot_time()), machine_id=_machine_id(),
                     pid_namespace=_pid_namespace())


@dataclass(frozen=True)
class EngineEntry:
    """One engine wfc started in a project.

    Attributes:
        pipeline_id: The pipeline the engine was started for.
        engine: The engine process's identity.
        where: Where the engine process runs.
    """

    pipeline_id: str
    engine: ProcessIdentity
    where: RunsWhere

    def to_json(self) -> dict[str, Any]:
        """The entry as the ledger stores it."""
        return {"pipeline_id": self.pipeline_id, "engine": self.engine.to_json(),
                "where": self.where.to_json()}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> EngineEntry:
        """Read an entry the ledger stored.

        Args:
            data: ``{"pipeline_id": str, "engine": {...}, "where": {...}}``.

        Returns:
            The entry.
        """
        return cls(pipeline_id=str(data["pipeline_id"]),
                   engine=ProcessIdentity.from_json(data["engine"]),
                   where=RunsWhere.from_json(data["where"]))


def read_engine_entries(project_root: Path | str) -> list[EngineEntry]:
    """Read the engines on record for a project.

    Args:
        project_root: The wfc project root.

    Returns:
        The entries, oldest first; an empty list when the ledger is missing,
        cannot be read or does not hold what a ledger holds.
    """
    path = layout.engine_starts_path(Path(project_root))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [EngineEntry.from_json(item) for item in data["entries"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def _store(project_root: Path | str, entries: list[EngineEntry]) -> None:
    """Replace the ledger, whole.

    Args:
        project_root: The wfc project root.
        entries: The entries to write.

    Raises:
        OSError: The ledger could not be written.
    """
    path = layout.engine_starts_path(Path(project_root))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(
            {"entries": [e.to_json() for e in entries]}, indent=2),
            encoding="utf-8")
        replace_file(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def add_engine_entry(project_root: Path | str, pipeline_id: str,
                     pid: int) -> EngineEntry:
    """Put an engine that has just been started on record.

    Args:
        project_root: The wfc project root.
        pipeline_id: The pipeline the engine was started for.
        pid: The engine process's id.

    Returns:
        The entry written: the process's identity as read now, and this
        process's mark. The entries already on disk are kept.

    Raises:
        OSError: The ledger could not be written.
    """
    entry = EngineEntry(pipeline_id=pipeline_id, engine=process_identity(pid),
                        where=where_this_runs())
    _store(project_root, [*read_engine_entries(project_root), entry])
    return entry


def drop_engine_entries(project_root: Path | str,
                        dropped: list[EngineEntry]) -> None:
    """Take entries off the record, keeping every other entry on disk.

    Args:
        project_root: The wfc project root.
        dropped: Entries as :func:`read_engine_entries` gave them; an entry
            is taken off when one on disk is equal to it.

    Raises:
        OSError: The ledger could not be written.
    """
    if not dropped:
        return
    entries = read_engine_entries(project_root)
    kept = [entry for entry in entries if entry not in dropped]
    if len(kept) != len(entries):
        _store(project_root, kept)
