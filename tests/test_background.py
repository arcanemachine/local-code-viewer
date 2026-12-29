"""Tests for the background commands, run as real processes on a free port."""

from __future__ import annotations

import contextlib
import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent


@contextlib.contextmanager
def answering_server(body: str):
    """Serve ``body`` for every request, and yield the port."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - name mandated by BaseHTTPRequestHandler
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, format: str, *args: object) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()


class BackgroundTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name).resolve()
        self.state = self.root / "state"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.addCleanup(self.run_command, "stop")

    def run_command(
        self, command: str, *options: str, port: int | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable, "-m", "local_code_viewer", command,
                "--port", str(port or self.port), *options,
            ],
            cwd=self.root,
            env={
                **os.environ,
                "PYTHONPATH": str(CHECKOUT),
                "XDG_STATE_HOME": str(self.state),
            },
            capture_output=True,
            text=True,
            timeout=30,
        )

    def start(self) -> subprocess.CompletedProcess[str]:
        return self.run_command("start", "--root", str(self.root))

    def test_start_leaves_a_viewer_that_status_finds(self) -> None:
        started = self.start()
        status = self.run_command("status")

        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(status.returncode, 0)
        self.assertIn(f"http://127.0.0.1:{self.port} (pid ", status.stdout)
        self.assertIn(str(self.root), status.stdout)
        self.assertIn(status.stdout, started.stdout)

    def test_start_detaches_the_viewer_from_the_terminal(self) -> None:
        started = self.start()

        self.assertEqual(started.returncode, 0, started.stderr)
        pid = int(started.stdout.partition("(pid ")[2].partition(")")[0])
        self.assertEqual(os.getsid(pid), pid)

    def test_start_logs_the_viewer_output(self) -> None:
        started = self.start()

        self.assertEqual(started.returncode, 0, started.stderr)
        log = self.state / "local-code-viewer" / f"{self.port}.log"
        self.assertIn("listening on", log.read_text(encoding="utf-8"))

    def test_start_shows_a_viewer_that_is_already_running(self) -> None:
        self.start()
        running = self.run_command("status").stdout

        again = self.start()

        self.assertEqual(again.returncode, 0)
        self.assertIn("Already running", again.stdout)
        self.assertIn(running, again.stdout)

    def test_start_without_a_root_or_map_is_refused(self) -> None:
        refused = self.run_command("start")

        self.assertEqual(refused.returncode, 2)
        self.assertIn("start --root", refused.stderr)
        self.assertEqual(self.run_command("status").returncode, 1)

    def test_start_accepts_a_map_as_its_scope(self) -> None:
        started = self.run_command("start", "--map", f"/container={self.root}")

        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn(f"/container -> {self.root}", started.stdout)

    def test_start_reports_why_the_viewer_exited(self) -> None:
        # Bound but not listening: a probe finds nothing, yet the viewer cannot bind.
        with socket.socket() as blocker:
            blocker.bind(("127.0.0.1", 0))
            failed = self.run_command(
                "start", "--root", str(self.root), port=blocker.getsockname()[1]
            )

        self.assertEqual(failed.returncode, 1)
        self.assertIn("cannot listen", failed.stderr)

    def test_commands_report_a_port_held_by_something_else(self) -> None:
        with answering_server("something else\n") as port:
            for command, *options in (
                ["start", "--root", str(self.root)], ["status"], ["stop"]
            ):
                with self.subTest(command=command):
                    result = self.run_command(command, *options, port=port)

                    self.assertEqual(result.returncode, 1)
                    self.assertIn("does not answer as a viewer", result.stderr)

    def test_stop_stops_the_viewer(self) -> None:
        self.start()

        stopped = self.run_command("stop")

        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertEqual(self.run_command("status").returncode, 1)

    def test_stop_with_nothing_running_succeeds(self) -> None:
        stopped = self.run_command("stop")

        self.assertEqual(stopped.returncode, 0)
        self.assertIn("No viewer is running", stopped.stdout)

    def test_stop_does_not_signal_a_process_that_is_not_a_viewer(self) -> None:
        bystander = subprocess.Popen(["sleep", "60"])
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.kill)

        with answering_server(f"ok pid={bystander.pid}\n") as port:
            refused = self.run_command("stop", port=port)

        self.assertEqual(refused.returncode, 1)
        self.assertIn("nothing was signalled", refused.stderr)
        self.assertIsNone(bystander.poll())

    def test_stop_says_when_the_pid_is_not_visible(self) -> None:
        # Above the largest pid Linux hands out, so no such process exists.
        with answering_server("ok pid=4194305\n") as port:
            refused = self.run_command("stop", port=port)

        self.assertEqual(refused.returncode, 1)
        self.assertIn("not visible from here", refused.stderr)


if __name__ == "__main__":
    unittest.main()
