"""How a session's container reaches a service on the host.

A dev-loop session's read service runs on the host while the container runs.
Which address it listens on, the name the container uses for the host, and
any ``docker run`` flag that makes that name resolve depend on the engine
and the platform. :func:`host_reach` is the rule, pure, with its decision
table (engine, platform: listens on / container uses / run flag):

- docker, win32 or darwin: ``127.0.0.1`` / ``host.docker.internal`` / add-host
- docker, linux: the bridge gateway / ``host.docker.internal`` / add-host
- docker, linux, no usable gateway: no address / none / add-host
- docker, any other platform: no address / none / add-host
- apptainer, any: ``127.0.0.1`` / ``127.0.0.1`` / none

- **Docker Desktop** (Windows, macOS) forwards ``host.docker.internal`` to
  the host's loopback, so the service listens on ``127.0.0.1`` and no other
  machine can reach it.
- **Docker on Linux** does not: ``127.0.0.1`` on the host is not reachable
  from the bridge. The service listens on the default bridge's gateway
  address, asked of Docker, which this machine's containers reach and other
  machines do not. Never ``0.0.0.0``. When Docker names no usable gateway
  there is no address: the session starts without the service.
- **Every Docker session** gets ``--add-host=host.docker.internal:host-gateway``,
  so the argv is one shape on every platform (Docker Desktop resolves the
  name itself; the flag is harmless there).
- **Apptainer** shares the host's network: ``127.0.0.1`` both ways, no flag.
  No dev-loop verb launches Apptainer today.

The rule returns values; it never starts or imports the service.
"""

from __future__ import annotations

import ipaddress
import sys
from dataclasses import dataclass

from axiom_annotations import Step, task

#: The name a Docker container reaches the host by.
DOCKER_HOST_NAME = "host.docker.internal"
#: The ``docker run`` flag that makes :data:`DOCKER_HOST_NAME` resolve on every
#: platform (``host-gateway`` is the bridge's gateway on Linux).
ADD_HOST_FLAG = f"--add-host={DOCKER_HOST_NAME}:host-gateway"
#: The loopback address a service listens on where the container shares the
#: host's loopback (Docker Desktop's forwarding, Apptainer's host network).
LOOPBACK = "127.0.0.1"
#: The engines the rule knows.
ENGINES = ("docker", "apptainer")
#: The platforms (``sys.platform``) where Docker is Docker Desktop.
DOCKER_DESKTOP_PLATFORMS = ("win32", "darwin")


@dataclass(frozen=True)
class HostReach:
    """Where a session's host service listens and how the container reaches it.

    Attributes:
        bind_host: The address the service listens on, or ``None`` when no
            address can be had (then ``reason`` says why).
        container_host: The host name or address the container uses for the
            host, or ``None`` with no address.
        run_flags: Flags the session's ``docker run`` gets.
        reason: Why there is no address; empty when there is one.
    """

    bind_host: str | None
    container_host: str | None
    run_flags: tuple[str, ...] = ()
    reason: str = ""


def _usable_gateway(answer: str | None) -> tuple[str | None, str]:
    """Return ``(address, "")`` for a gateway the service may listen on, or ``(None, why)``."""
    if not answer:
        return None, "Docker named no gateway address for its default bridge network"
    try:
        address = ipaddress.ip_address(answer.strip())
    except ValueError:
        return None, f"Docker's bridge gateway {answer!r} is not an IP address"
    if address.is_unspecified:
        return None, (f"Docker's bridge gateway is {answer!r}, which is every "
                      f"interface; the service never listens there")
    if not (address.is_private or address.is_loopback):
        return None, (f"Docker's bridge gateway {answer!r} is a public address; "
                      f"the service listens on a private one only")
    return str(address), ""


def host_reach(engine: str, platform: str, bridge_gateway: str | None = None) -> HostReach:
    """The rule: where the service listens and how the container reaches it.

    Args:
        engine: ``"docker"`` or ``"apptainer"``.
        platform: ``sys.platform`` of the host (``"win32"``, ``"darwin"``,
            ``"linux"``).
        bridge_gateway: Docker's default bridge gateway address, as Docker
            answered (Docker on Linux only; ``None`` when it named none).

    Returns:
        The :class:`HostReach`. Docker on Linux with no usable gateway, or a
        platform the rule has no row for, has no address and says why.

    Raises:
        ValueError: An engine the rule does not know.
    """
    if engine == "apptainer":
        return HostReach(bind_host=LOOPBACK, container_host=LOOPBACK)
    if engine != "docker":
        raise ValueError(f"No host-reach rule for the engine {engine!r}; "
                         f"known: {', '.join(ENGINES)}.")
    flags = (ADD_HOST_FLAG,)
    if platform in DOCKER_DESKTOP_PLATFORMS:
        return HostReach(bind_host=LOOPBACK, container_host=DOCKER_HOST_NAME,
                         run_flags=flags)
    if platform.startswith("linux"):
        address, why = _usable_gateway(bridge_gateway)
        if address is None:
            return HostReach(bind_host=None, container_host=None, run_flags=flags,
                             reason=why)
        return HostReach(bind_host=address, container_host=DOCKER_HOST_NAME,
                         run_flags=flags)
    return HostReach(bind_host=None, container_host=None, run_flags=flags,
                     reason=f"no rule says how a Docker container reaches the host "
                            f"on the platform {platform!r}")


@task(purpose="Answer how this machine's session containers reach a service on "
              "the host: the address to listen on, the name the container uses, "
              "the docker run flag; Docker is asked for its bridge gateway on "
              "Linux only",
      inputs="the engine (docker today); the host's platform",
      outputs="a HostReach, with no address and the reason when none can be had",
      critical="Never 0.0.0.0: Linux listens on the default bridge's gateway, "
               "Docker Desktop and Apptainer on 127.0.0.1")
def session_host_reach(engine: str = "docker", platform: str | None = None) -> HostReach:
    """Apply :func:`host_reach` on this machine, asking Docker what only it knows.

    Args:
        engine: The session's engine.
        platform: The host's ``sys.platform``; this process's when ``None``.

    Returns:
        The :class:`HostReach`.
    """
    口 = Step(step_num=1, name="Ask Docker its bridge gateway",
             purpose="Only Docker on Linux needs it; nothing else asks Docker")
    platform = platform or sys.platform
    gateway = None
    if engine == "docker" and platform.startswith("linux"):
        from . import docker as docker_runner

        gateway = docker_runner.bridge_gateway()
    口 = Step(step_num=2, name="Apply the rule",
             purpose="Engine by platform: the address, the name, the flag")
    return host_reach(engine, platform, gateway)
