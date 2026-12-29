"""Start, find and stop a viewer that runs in the background.

The port is the only address: whichever viewer answers there says which process
it is, so there is no pid file to go stale.
"""

from __future__ import annotations

import http.client
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .config import HEALTH_PATH

REQUEST_TIMEOUT_SECONDS = 2
WAIT_SECONDS = 10
POLL_SECONDS = 0.05
MAX_HEALTH_BYTES = 65536


class PortTakenError(Exception):
    """Raised when something other than a viewer holds the port."""


@dataclass(frozen=True)
class RunningViewer:
    """What a viewer says about itself."""

    pid: int
    roots: str


def find_viewer(port: int) -> RunningViewer | None:
    """Return the viewer on ``port``, or None when nothing is listening there.

    Raises :class:`PortTakenError` when something else answers.
    """
    connection = http.client.HTTPConnection(
        "127.0.0.1", port, timeout=REQUEST_TIMEOUT_SECONDS
    )
    try:
        connection.request("GET", HEALTH_PATH)
        response = connection.getresponse()
        body = response.read(MAX_HEALTH_BYTES).decode("utf-8", errors="replace")
    except ConnectionRefusedError:
        return None
    except (OSError, http.client.HTTPException) as exc:
        raise PortTakenError from exc
    finally:
        connection.close()
    first_line, _, roots = body.partition("\n")
    answer = re.fullmatch(r"ok pid=([1-9][0-9]*)", first_line)
    if response.status != 200 or answer is None:
        raise PortTakenError
    return RunningViewer(pid=int(answer[1]), roots=roots.rstrip("\n"))


def start_viewer(arguments: Sequence[str], port: int) -> int:
    """Start a viewer with ``arguments`` and wait until it answers on ``port``."""
    try:
        running = find_viewer(port)
    except PortTakenError:
        return _report_port_taken(port)
    if running is not None:
        print("Already running; the options given now were not applied.")
        _print_viewer(running, port)
        return 0

    log_path = _log_path(port)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = log_path.open("wb")
    except OSError as exc:
        return _fail(f"cannot write the log file: {exc}")
    with log:
        process = subprocess.Popen(
            [sys.executable, "-m", "local_code_viewer", *arguments],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )

    deadline = time.monotonic() + WAIT_SECONDS
    viewer = None
    while viewer is None and process.poll() is None and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        viewer = _find_viewer_with_pid(process.pid, port)
    if viewer is None:
        if process.poll() is None:
            process.kill()
            process.wait()
            return _fail(f"the viewer did not answer in time; see {log_path}")
        output = log_path.read_text(encoding="utf-8", errors="replace").rstrip()
        return _fail(f"the viewer exited at once:\n{output}")
    _print_viewer(viewer, port)
    print(f"Log: {log_path}")
    return 0


def show_viewer_status(port: int) -> int:
    """Print the viewer on ``port``; the exit status is 1 when there is none."""
    try:
        viewer = find_viewer(port)
    except PortTakenError:
        return _report_port_taken(port)
    if viewer is None:
        print(f"No viewer is running on {_address(port)}")
        return 1
    _print_viewer(viewer, port)
    return 0


def stop_viewer(port: int) -> int:
    """Stop the viewer on ``port``, once its pid is confirmed to be a viewer."""
    try:
        viewer = find_viewer(port)
    except PortTakenError:
        return _report_port_taken(port)
    if viewer is None:
        print(f"No viewer is running on {_address(port)}")
        return 0
    if not _runs_viewer(viewer.pid):
        return _fail(
            f"the viewer on {_address(port)} says its pid is {viewer.pid}, but that "
            "process is not visible from here as a viewer, so nothing was signalled. "
            "If the viewer runs on the host and this is a container, stop it on the host."
        )
    try:
        os.kill(viewer.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        return _fail(f"not allowed to stop pid {viewer.pid}; it belongs to another user")
    deadline = time.monotonic() + WAIT_SECONDS
    while _find_viewer_with_pid(viewer.pid, port) is not None:
        if time.monotonic() > deadline:
            return _fail(f"pid {viewer.pid} was told to stop but still answers")
        time.sleep(POLL_SECONDS)
    print(f"Stopped the viewer on {_address(port)} (pid {viewer.pid})")
    return 0


def _runs_viewer(pid: int) -> bool:
    """Report whether ``pid`` is a viewer among the processes visible from here."""
    try:
        command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    as_module = (b"-m", b"local_code_viewer") in zip(command, command[1:])
    as_installed_script = os.path.basename(b"".join(command[1:2])) == b"local-code-viewer"
    return as_module or as_installed_script


def _find_viewer_with_pid(pid: int, port: int) -> RunningViewer | None:
    """Return the viewer on ``port`` only when it is the process ``pid``."""
    try:
        viewer = find_viewer(port)
    except PortTakenError:
        return None
    return viewer if viewer is not None and viewer.pid == pid else None


def _log_path(port: int) -> Path:
    state_home = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(state_home) / "local-code-viewer" / f"{port}.log"


def _address(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def _print_viewer(viewer: RunningViewer, port: int) -> None:
    print(f"Local code viewer running on {_address(port)} (pid {viewer.pid})")
    print(viewer.roots)


def _report_port_taken(port: int) -> int:
    return _fail(f"port {port} is held by something that does not answer as a viewer")


def _fail(message: str) -> int:
    print(f"local-code-viewer: {message}", file=sys.stderr)
    return 1
