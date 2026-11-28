import contextlib
import fcntl
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from unittest import mock

from helysium.parser import parse_args
from helysium.subcommands import record

FAKE_MONITORS = [{"name": "eDP-1", "focused": True, "x": 0, "y": 0, "width": 1920, "height": 1200, "refreshRate": 60.0}]


def _write_fake_gsr(bin_dir: Path, body: str) -> Path:
    script = bin_dir / "gpu-screen-recorder"
    script.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class TestRecordParser(unittest.TestCase):
    def test_explicit_actions_and_json_flag(self) -> None:
        for action in ("start", "stop", "pause", "resume", "status"):
            with mock.patch.object(sys, "argv", ["helysium", "record", action, "--json"]):
                _, args = parse_args()
            self.assertEqual(args.action, action)
            self.assertTrue(args.json)

    def test_legacy_toggle_flags_preserved(self) -> None:
        with mock.patch.object(sys, "argv", ["helysium", "record", "-r", "-s", "-c"]):
            _, args = parse_args()
        self.assertIsNone(args.action)
        self.assertEqual(args.region, "slurp")
        self.assertTrue(args.sound)
        self.assertTrue(args.clipboard)
        self.assertFalse(args.json)


class TestRecordLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="helysium-rec-test-")
        self.tmp = Path(self._tmp.name)
        self.state_dir = self.tmp / "state"
        self.recs_dir = self.tmp / "recordings"
        self.bin_dir = self.tmp / "bin"
        self.state_dir.mkdir(parents=True)
        self.recs_dir.mkdir(parents=True)
        self.bin_dir.mkdir(parents=True)
        self._spawned_pids: list[int] = []

        self._patches = [
            mock.patch("helysium.subcommands.record.recording_state_dir", self.state_dir),
            mock.patch("helysium.subcommands.record.recording_path", self.state_dir / "recording.mp4"),
            mock.patch("helysium.subcommands.record.recording_notif_path", self.state_dir / "notifid.txt"),
            mock.patch("helysium.subcommands.record.recording_session_path", self.state_dir / "session.json"),
            mock.patch("helysium.subcommands.record.recording_lock_path", self.state_dir / "record.lock"),
            mock.patch("helysium.subcommands.record.recording_last_error_path", self.state_dir / "last_error.json"),
            mock.patch("helysium.subcommands.record.recordings_dir", self.recs_dir),
            mock.patch("helysium.subcommands.record.STARTUP_CHECK_SECONDS", 0.2),
            mock.patch("helysium.subcommands.record.STARTUP_POLL_INTERVAL", 0.02),
            mock.patch("helysium.subcommands.record.STOP_POLL_INTERVAL", 0.02),
            mock.patch("helysium.subcommands.record.hypr.message", return_value=FAKE_MONITORS),
            mock.patch("helysium.subcommands.record.notify", return_value="101"),
            mock.patch("helysium.subcommands.record.close_notification"),
            mock.patch("helysium.subcommands.record.check_optional_binary", return_value=None),
            mock.patch("helysium.subcommands.record.get_config", return_value={}),
            mock.patch.dict(os.environ, {"PATH": f"{self.bin_dir}:{os.environ.get('PATH', '')}"}),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        session = record._read_json_file(self.state_dir / "session.json")
        if session and isinstance(session.get("pid"), int):
            self._spawned_pids.append(session["pid"])
        for pid in self._spawned_pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _run_cmd(
        self,
        action: str | None = None,
        *,
        region: str | None = None,
        sound: bool = False,
        pause: bool = False,
        clipboard: bool = False,
        json_mode: bool = True,
        clear_error: bool = False,
    ) -> tuple[int, dict | None, str]:
        args = Namespace(
            action=action,
            region=region,
            sound=sound,
            pause=pause,
            clipboard=clipboard,
            json=json_mode,
            clear_error=clear_error,
        )
        out = io.StringIO()
        err = io.StringIO()
        rc = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                record.Command(args).run()
            except SystemExit as exc:
                rc = int(exc.code) if isinstance(exc.code, int) else 1
        payload = None
        if json_mode and out.getvalue().strip():
            payload = json.loads(out.getvalue().strip().splitlines()[-1])
        return rc, payload, err.getvalue()

    def _install_standard_fake_gsr(self, sig_log: Path | None = None, write_video: bool = True) -> None:
        log_stmt = f'echo "$1" >> "{sig_log}"' if sig_log else ":"
        write_stmt = 'printf "fake-mp4-ftyp-data" > "$OUT"' if write_video else ":"
        _write_fake_gsr(
            self.bin_dir,
            f"""
OUT=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "-o" ]]; then shift; OUT="$1"; fi
  shift
done
on_sigint() {{
  {log_stmt.replace('$1', 'SIGINT')}
  {write_stmt}
  exit 0
}}
on_sigusr2() {{
  {log_stmt.replace('$1', 'SIGUSR2')}
}}
trap on_sigint INT
trap on_sigusr2 USR2
while true; do
  sleep 0.05 &
  wait $! || true
done
""",
        )

    def test_start_status_pause_resume_stop_full_lifecycle(self) -> None:
        sig_log = self.tmp / "signals.log"
        self._install_standard_fake_gsr(sig_log=sig_log)

        rc, data, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(data["state"], "recording")
        self.assertIsInstance(data["pid"], int)
        self.assertTrue((self.state_dir / "session.json").is_file())

        rc, st, _ = self._run_cmd("status")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(st["state"], "recording")
        self.assertEqual(st["pid"], data["pid"])

        # Pause + idempotent second pause (only 1 SIGUSR2 sent)
        rc, p1, _ = self._run_cmd("pause")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(p1["state"], "paused")
        rc, p2, _ = self._run_cmd("pause")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(p2["state"], "paused")

        # Resume
        rc, r1, _ = self._run_cmd("resume")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(r1["state"], "recording")

        # Stop via SIGINT + validated MP4 move
        rc, stopped, _ = self._run_cmd("stop")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(stopped["state"], "idle")
        out_path = Path(stopped["output_path"])
        self.assertTrue(out_path.is_file())
        self.assertGreater(out_path.stat().st_size, 0)
        self.assertFalse((self.state_dir / "session.json").exists())

        sigs = sig_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sigs.count("SIGUSR2"), 2)
        self.assertIn("SIGINT", sigs)

    def test_start_failure_captures_stderr_and_returns_nonzero(self) -> None:
        _write_fake_gsr(
            self.bin_dir,
            'echo "gsr error: KMS permission denied" >&2\nexit 1\n',
        )
        rc, data, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_ERROR)
        self.assertEqual(data["state"], "error")
        self.assertIn("KMS permission denied", data["error"])
        self.assertFalse((self.state_dir / "session.json").exists())

        # status --json reports the persisted error
        rc, st, _ = self._run_cmd("status")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(st["state"], "error")
        self.assertIn("KMS permission denied", st["error"])

    def test_slurp_cancel_returns_exit_cancelled(self) -> None:
        self._install_standard_fake_gsr()
        fake_slurp = self.bin_dir / "slurp"
        fake_slurp.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        fake_slurp.chmod(0o755)

        rc, data, _ = self._run_cmd("start", region="slurp")
        self.assertEqual(rc, record.EXIT_CANCELLED)
        self.assertEqual(data["state"], "idle")
        self.assertTrue(data["cancelled"])
        self.assertFalse((self.state_dir / "session.json").exists())

    def test_stop_timeout_does_not_move_temp_file(self) -> None:
        _write_fake_gsr(
            self.bin_dir,
            """
trap '' INT TERM
while true; do sleep 1; done
""",
        )
        rc, started, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)
        self._spawned_pids.append(started["pid"])

        with (
            mock.patch("helysium.subcommands.record.STOP_SIGINT_TIMEOUT", 0.1),
            mock.patch("helysium.subcommands.record.STOP_SIGTERM_TIMEOUT", 0.1),
        ):
            rc, stopped, _ = self._run_cmd("stop")
        self.assertEqual(rc, record.EXIT_ERROR)
        self.assertEqual(stopped["state"], "error")
        self.assertIn("timed out", stopped["error"])
        self.assertEqual(list(self.recs_dir.glob("*.mp4")), [])

    def test_stop_with_missing_or_empty_mp4_fails_without_overwriting_existing(self) -> None:
        existing = self.recs_dir / "existing.mp4"
        existing.write_bytes(b"keep-me")
        self._install_standard_fake_gsr(write_video=False)

        rc, _, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)

        rc, stopped, _ = self._run_cmd("stop")
        self.assertEqual(rc, record.EXIT_ERROR)
        self.assertEqual(stopped["state"], "error")
        self.assertIn("no valid video file", stopped["error"])
        self.assertEqual(existing.read_bytes(), b"keep-me")

    def test_external_gsr_process_is_never_affected(self) -> None:
        self._install_standard_fake_gsr()
        ext = subprocess.Popen(
            [str(self.bin_dir / "gpu-screen-recorder"), "-o", str(self.tmp / "external.mp4")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(0.05)

            # status ignores external process
            rc, st, _ = self._run_cmd("status")
            self.assertEqual(rc, record.EXIT_OK)
            self.assertEqual(st["state"], "idle")

            # stop returns conflict and leaves external process alive
            rc, stopped, _ = self._run_cmd("stop")
            self.assertEqual(rc, record.EXIT_CONFLICT)
            self.assertIsNone(ext.poll())
        finally:
            ext.kill()
            ext.wait()

    def test_stale_or_reused_pid_is_detected_and_not_killed(self) -> None:
        # Spawn a non-recorder process (sleep) and forge session.json with its PID & wrong start ticks
        sleeper = subprocess.Popen(["sleep", "30"])
        try:
            record.atomic_dump(
                self.state_dir / "session.json",
                {
                    "pid": sleeper.pid,
                    "proc_start_ticks": 1,  # wrong start time (simulates PID reuse)
                    "cmdline_exe": "gpu-screen-recorder",
                    "temp_path": str(self.state_dir / "stale.mp4"),
                    "stderr_log": "",
                    "started_at": time.time() - 10,
                    "paused": False,
                },
            )

            rc, st, _ = self._run_cmd("status")
            self.assertEqual(rc, record.EXIT_OK)
            self.assertEqual(st["state"], "error")
            self.assertIn("terminated unexpectedly", st["error"])
            self.assertIsNone(sleeper.poll(), "reused PID must never be killed")
            self.assertFalse((self.state_dir / "session.json").exists())
        finally:
            sleeper.kill()
            sleeper.wait()

    def test_unexpected_process_crash_reported_by_status(self) -> None:
        self._install_standard_fake_gsr()
        rc, started, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)

        os.kill(started["pid"], signal.SIGKILL)
        # Wait briefly for kernel to reap / mark zombie
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            info = record._read_proc_info(started["pid"])
            if info is None or info[0] == "Z":
                break
            time.sleep(0.02)

        rc, st, _ = self._run_cmd("status")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(st["state"], "error")
        self.assertIn("terminated unexpectedly", st["error"])

    def test_concurrent_calls_and_double_start_return_conflict(self) -> None:
        self._install_standard_fake_gsr()
        # Hold exclusive lock externally to simulate concurrent transition
        lock_file = self.state_dir / "record.lock"
        fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, data, _ = self._run_cmd("start")
            self.assertEqual(rc, record.EXIT_CONFLICT)
            self.assertIn("already in progress", data["error"])
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # Active recording rejects second start with EXIT_CONFLICT
        rc, _, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)
        rc, dup, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_CONFLICT)
        self.assertIn("already running", dup["error"])

    def test_residual_temp_file_ignored_and_final_filename_collision_avoided(self) -> None:
        # Place a residual legacy recording.mp4 and a colliding destination filename
        residual = self.state_dir / "recording.mp4"
        residual.write_bytes(b"stale-residual")
        fixed_now = datetime(2026, 11, 28, 21, 15, 0)
        existing_dest = self.recs_dir / "recording_20261128_21-15-00.mp4"
        existing_dest.write_bytes(b"previous-recording")

        self._install_standard_fake_gsr(write_video=True)
        rc, _, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)

        with mock.patch("helysium.subcommands.record._unique_output_path", wraps=record._unique_output_path):
            with mock.patch("helysium.subcommands.record.datetime") as dt_mock:
                dt_mock.now.return_value = fixed_now
                rc, stopped, _ = self._run_cmd("stop")

        self.assertEqual(rc, record.EXIT_OK)
        out_path = Path(stopped["output_path"])
        self.assertEqual(out_path.name, "recording_20261128_21-15-00_1.mp4")
        self.assertEqual(existing_dest.read_bytes(), b"previous-recording")
        self.assertEqual(out_path.read_bytes(), b"fake-mp4-ftyp-data")

    def test_legacy_toggle_start_and_stop_still_work(self) -> None:
        self._install_standard_fake_gsr(write_video=True)
        # Bare `helysium record` starts
        rc, _, _ = self._run_cmd(action=None, json_mode=False)
        self.assertEqual(rc, record.EXIT_OK)
        self.assertTrue((self.state_dir / "session.json").is_file())

        # Bare `helysium record` again stops and produces MP4
        rc, _, _ = self._run_cmd(action=None, json_mode=False)
        self.assertEqual(rc, record.EXIT_OK)
        self.assertFalse((self.state_dir / "session.json").exists())
        self.assertEqual(len(list(self.recs_dir.glob("*.mp4"))), 1)

    def test_concurrent_status_during_stop_preserves_temp_mp4_and_finalizes(self) -> None:
        self._install_standard_fake_gsr(write_video=True)
        rc, _, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)

        session = json.loads((self.state_dir / "session.json").read_text(encoding="utf-8"))
        temp_mp4 = Path(session["temp_path"])
        stderr_log = Path(session["stderr_log"])

        observed_status: list[tuple[int, dict | None]] = []
        orig_wait = record.Command._wait_for_session_exit

        def wait_then_poll_status(cmd_self: record.Command, sess: dict, timeout: float) -> bool:
            exited = orig_wait(cmd_self, sess, timeout)
            # Critical window: stop() STILL holds record.lock, gpu-screen-recorder has EXITED,
            # and temp_mp4 has been flushed but NOT YET moved to recordings_dir.
            self.assertTrue(exited)
            self.assertTrue(temp_mp4.is_file(), "temp MP4 must exist before status poll")
            self.assertGreater(temp_mp4.stat().st_size, 0)

            st_rc, st_data, _ = self._run_cmd("status")
            observed_status.append((st_rc, st_data))

            # status must be strictly read-only while record.lock is held
            self.assertTrue(temp_mp4.is_file(), "concurrent status must never delete temp MP4")
            self.assertTrue((self.state_dir / "session.json").is_file(), "concurrent status must not remove session.json")
            self.assertTrue(stderr_log.is_file(), "concurrent status must not remove stderr_log")
            self.assertFalse((self.state_dir / "last_error.json").exists(), "concurrent status must not write fake crash")
            return exited

        with mock.patch.object(record.Command, "_wait_for_session_exit", wait_then_poll_status):
            rc, stopped, _ = self._run_cmd("stop")

        self.assertEqual(len(observed_status), 1)
        self.assertEqual(observed_status[0][0], record.EXIT_OK)
        self.assertEqual(observed_status[0][1]["state"], "recording")
        self.assertIsNone(observed_status[0][1]["error"])

        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(stopped["state"], "idle")
        final_mp4 = Path(stopped["output_path"])
        self.assertTrue(final_mp4.is_file())
        self.assertEqual(final_mp4.read_bytes(), b"fake-mp4-ftyp-data")
        self.assertFalse((self.state_dir / "session.json").exists())
        self.assertFalse(temp_mp4.exists())

    def test_legacy_toggle_during_transition_returns_conflict_without_mutating(self) -> None:
        self._install_standard_fake_gsr(write_video=True)
        rc, _, _ = self._run_cmd("start")
        self.assertEqual(rc, record.EXIT_OK)

        session = json.loads((self.state_dir / "session.json").read_text(encoding="utf-8"))
        temp_mp4 = Path(session["temp_path"])
        temp_mp4.write_bytes(b"in-flight-mp4")

        # Hold record.lock externally to simulate an active transition (e.g. stop in progress)
        lock_file = self.state_dir / "record.lock"
        fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Legacy `helysium record`
            rc_toggle, _, err_toggle = self._run_cmd(action=None, pause=False, json_mode=False)
            self.assertEqual(rc_toggle, record.EXIT_CONFLICT)
            self.assertIn("already in progress", err_toggle)

            # Legacy `helysium record -p`
            rc_pause, _, err_pause = self._run_cmd(action=None, pause=True, json_mode=False)
            self.assertEqual(rc_pause, record.EXIT_CONFLICT)
            self.assertIn("already in progress", err_pause)

            # Neither call mutated session or temp file
            self.assertTrue((self.state_dir / "session.json").is_file())
            self.assertTrue(temp_mp4.is_file())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # Clean up active session normally
        rc, _, _ = self._run_cmd("stop")
        self.assertEqual(rc, record.EXIT_OK)

    def test_last_error_boot_id_invalidation_and_clear_error_flag(self) -> None:
        # 1. Error from a previous boot is automatically cleared on status under lock
        record.atomic_dump(
            self.state_dir / "last_error.json",
            {"error": "old crash before reboot", "timestamp": time.time() - 3600, "boot_id": "previous-boot-id"},
        )
        with mock.patch("helysium.subcommands.record._current_boot_id", return_value="current-boot-id"):
            rc, st, _ = self._run_cmd("status")
        self.assertEqual(rc, record.EXIT_OK)
        self.assertEqual(st["state"], "idle")
        self.assertFalse((self.state_dir / "last_error.json").exists())

        # 2. Error from the current boot is preserved across status calls until explicitly cleared
        record.atomic_dump(
            self.state_dir / "last_error.json",
            {"error": "current boot failure", "timestamp": time.time(), "boot_id": "current-boot-id"},
        )
        with mock.patch("helysium.subcommands.record._current_boot_id", return_value="current-boot-id"):
            rc, st1, _ = self._run_cmd("status")
            self.assertEqual(rc, record.EXIT_OK)
            self.assertEqual(st1["state"], "error")
            self.assertEqual(st1["error"], "current boot failure")

            # While record.lock is held, status --clear-error does NOT erase last_error.json
            lock_file = self.state_dir / "record.lock"
            fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                rc_busy, st_busy, _ = self._run_cmd("status", clear_error=True)
                self.assertEqual(rc_busy, record.EXIT_OK)
                self.assertEqual(st_busy["state"], "idle")
                self.assertTrue((self.state_dir / "last_error.json").exists())
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

            # Once lock is free, status --clear-error acknowledges and clears last_error.json
            rc_clr, st_clr, _ = self._run_cmd("status", clear_error=True)
            self.assertEqual(rc_clr, record.EXIT_OK)
            self.assertEqual(st_clr["state"], "idle")
            self.assertFalse((self.state_dir / "last_error.json").exists())

        # 3. Invalid region in JSON mode persists last_error.json and emits structured error
        rc_inv, inv_data, _ = self._run_cmd("start", region="bad-region", json_mode=True)
        self.assertEqual(rc_inv, record.EXIT_ERROR)
        self.assertEqual(inv_data["state"], "error")
        self.assertIn("Invalid region", inv_data["error"])
        self.assertTrue((self.state_dir / "last_error.json").exists())


if __name__ == "__main__":
    unittest.main()
