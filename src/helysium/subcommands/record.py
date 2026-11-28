import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import time
import uuid
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from helysium.utils import deps, hypr
from helysium.utils.deps import check_optional_binary, fail_command, require_binary
from helysium.utils.notify import close_notification, notify
from helysium.utils.paths import (
    atomic_dump,
    get_config,
    recording_last_error_path,
    recording_lock_path,
    recording_notif_path,
    recording_path,
    recording_session_path,
    recording_state_dir,
    recordings_dir,
)

RECORDER = "gpu-screen-recorder"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CANCELLED = 2
EXIT_CONFLICT = 3

STARTUP_CHECK_SECONDS = 1.0
STARTUP_POLL_INTERVAL = 0.05
STOP_SIGINT_TIMEOUT = 10.0
STOP_SIGTERM_TIMEOUT = 3.0
STOP_POLL_INTERVAL = 0.05

# Handles the "Recording stopped" notification actions in a tiny detached shell
# process, so `helysium record` can exit as soon as the recording is saved.
_STOPPED_NOTIF_HANDLER = r"""
path=$1
uri=$2
directory=$3

action=$(notify-send -a helysium-cli \
    --action=watch=Watch \
    --action=open=Open \
    --action=delete=Delete \
    "Recording stopped" \
    "Recording saved in $path") || exit 0

case "$action" in
    watch)
        exec xdg-open "$path"
        ;;
    open)
        if ! dbus-send --session \
            --dest=org.freedesktop.FileManager1 \
            --type=method_call \
            /org/freedesktop/FileManager1 \
            org.freedesktop.FileManager1.ShowItems \
            "array:string:$uri" \
            "string:"; then
            exec xdg-open "$directory"
        fi
        ;;
    delete)
        rm -f -- "$path"
        ;;
esac
"""


def _read_proc_info(pid: int) -> tuple[str, int, str] | None:
    """Return (state_char, starttime_ticks, cmdline) from /proc/<pid>, or None if gone."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    proc_dir = Path("/proc") / str(pid)
    try:
        stat_text = (proc_dir / "stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_text.rfind(")")
        if rparen == -1:
            return None
        fields = stat_text[rparen + 2 :].split()
        # After "(comm) ", fields[0] is state (field 3), fields[19] is starttime (field 22).
        if len(fields) <= 19:
            return None
        state_char = fields[0]
        starttime = int(fields[19])

        raw_cmdline = (proc_dir / "cmdline").read_bytes()
        cmdline = " ".join(part.decode("utf-8", errors="replace") for part in raw_cmdline.split(b"\x00") if part)
        return state_char, starttime, cmdline
    except (OSError, ValueError):
        return None


def _is_session_process_alive(session: dict[str, Any]) -> bool:
    """Verify the tracked PID is alive, non-zombie, has the same start time, and matches the recorder."""
    pid = session.get("pid")
    expected_ticks = session.get("proc_start_ticks")
    expected_exe = str(session.get("cmdline_exe") or RECORDER)
    if not isinstance(pid, int) or pid <= 0 or not isinstance(expected_ticks, int):
        return False

    info = _read_proc_info(pid)
    if info is None:
        return False
    state_char, starttime, cmdline = info
    if state_char == "Z":
        return False
    if starttime != expected_ticks:
        return False
    if not cmdline:
        return False
    first_arg = cmdline.split()[0]
    if Path(first_arg).name == expected_exe or expected_exe in cmdline:
        return True
    return False


def _current_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _unlink_quiet(path: Path | str | None) -> None:
    if not path:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _read_stderr_snippet(path: Path | str | None, max_chars: int = 500) -> str:
    if not path:
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace").strip()
        if len(text) > max_chars:
            return text[-max_chars:]
        return text
    except OSError:
        return ""


def _unique_output_path(directory: Path, now: datetime | None = None) -> Path:
    """Return a non-colliding final MP4 path inside directory (never overwrites existing recordings)."""
    ts = (now or datetime.now()).strftime("%Y%m%d_%H-%M-%S")
    base = f"recording_{ts}"
    candidate = directory / f"{base}.mp4"
    counter = 1
    while candidate.exists():
        candidate = directory / f"{base}_{counter}.mp4"
        counter += 1
    return candidate


def _payload(
    *,
    state: str,
    pid: int | None = None,
    started_at: float | None = None,
    elapsed: int = 0,
    output_path: str | None = None,
    cancelled: bool = False,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "state": state,
        "pid": pid,
        "started_at": started_at,
        "elapsed": elapsed,
        "output_path": output_path,
        "cancelled": cancelled,
        "error": error,
    }


class _LockBusyError(RuntimeError):
    """Raised when another recorder transition currently holds the exclusive lock."""


@contextlib.contextmanager
def _exclusive_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _LockBusyError("another recorder operation is already in progress") from exc
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class Command:
    args: Namespace

    def __init__(self, args: Namespace) -> None:
        self.args = args

    @property
    def json_mode(self) -> bool:
        return bool(getattr(self.args, "json", False))

    @property
    def action(self) -> str | None:
        return getattr(self.args, "action", None)

    def _emit_json(self, data: dict[str, Any]) -> None:
        if self.json_mode:
            print(json.dumps(data))

    def _save_last_error(self, message: str) -> None:
        atomic_dump(
            recording_last_error_path,
            {"error": message, "timestamp": time.time(), "boot_id": _current_boot_id()},
        )

    def _clear_last_error(self) -> None:
        _unlink_quiet(recording_last_error_path)

    def _fail(self, message: str, *, code: int = EXIT_ERROR, state: str = "error", persist_error: bool = True) -> None:
        if persist_error and code == EXIT_ERROR:
            self._save_last_error(message)
        if self.json_mode:
            self._emit_json(_payload(state=state, error=message))
            raise SystemExit(code)
        if code == EXIT_ERROR:
            fail_command(message)
        import sys

        print(f":: Error: {message}", file=sys.stderr)
        raise SystemExit(code)

    def _cleanup_stale_session(self, session: dict[str, Any], *, record_crash: bool) -> str | None:
        stderr_detail = _read_stderr_snippet(session.get("stderr_log"))
        _unlink_quiet(recording_session_path)
        _unlink_quiet(session.get("temp_path"))
        _unlink_quiet(session.get("stderr_log"))
        if session.get("notif_id"):
            close_notification(str(session["notif_id"]))
        if record_crash:
            msg = "recording process terminated unexpectedly"
            if stderr_detail:
                msg = f"{msg}: {stderr_detail}"
            self._save_last_error(msg)
            return msg
        return None

    def _load_active_session(self, *, record_crash: bool = False) -> tuple[dict[str, Any] | None, str | None]:
        session = _read_json_file(recording_session_path)
        if session is None:
            return None, None
        if _is_session_process_alive(session):
            return session, None
        crash_msg = self._cleanup_stale_session(session, record_crash=record_crash)
        return None, crash_msg

    def run(self) -> None:
        act = self.action
        if act == "start":
            self.start()
        elif act == "stop":
            self.stop()
        elif act == "pause":
            self.pause()
        elif act == "resume":
            self.resume()
        elif act == "status":
            self.status()
        elif getattr(self.args, "pause", False):
            # Legacy toggle pause/resume under a single exclusive lock
            try:
                with _exclusive_lock(recording_lock_path):
                    session, _ = self._load_active_session(record_crash=False)
                    target_paused = not (bool(session) and bool(session.get("paused")))
                    self._set_paused_locked(target_paused=target_paused)
            except _LockBusyError as exc:
                self._fail(str(exc), code=EXIT_CONFLICT, state="error", persist_error=False)
        else:
            # Legacy toggle start/stop based strictly on HelysIum's tracked session under a single lock
            try:
                with _exclusive_lock(recording_lock_path):
                    session, _ = self._load_active_session(record_crash=False)
                    if session is not None:
                        self._stop_locked()
                    else:
                        self._start_locked()
            except _LockBusyError as exc:
                self._fail(str(exc), code=EXIT_CONFLICT, state="error", persist_error=False)

    def proc_running(self) -> bool:
        """Return True iff HelysIum's tracked recording process is alive (read-only)."""
        session = _read_json_file(recording_session_path)
        return bool(session is not None and _is_session_process_alive(session))

    def intersects(self, a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
        return a[0] < b[0] + b[2] and a[0] + a[2] > b[0] and a[1] < b[1] + b[3] and a[1] + a[3] > b[1]

    def _emit_status_payload(self, payload: dict[str, Any], text: str) -> None:
        if self.json_mode:
            self._emit_json(payload)
        else:
            print(text)

    def status(self) -> None:
        try:
            with _exclusive_lock(recording_lock_path):
                self._status_locked()
        except _LockBusyError:
            self._status_readonly()

    def _status_readonly(self) -> None:
        """Strictly read-only status when a transition holds record.lock (never mutates files)."""
        session = _read_json_file(recording_session_path)
        if session is not None:
            started_at = float(session.get("started_at", time.time()))
            elapsed = max(0, int(time.time() - started_at))
            state = "paused" if session.get("paused") else "recording"
            pid = int(session["pid"]) if isinstance(session.get("pid"), int) else None
            payload = _payload(
                state=state,
                pid=pid,
                started_at=started_at,
                elapsed=elapsed,
            )
            self._emit_status_payload(payload, f"{state} (pid={pid}, elapsed={elapsed}s)")
            return

        self._emit_status_payload(_payload(state="idle"), "idle")

    def _status_locked(self) -> None:
        session, crash_msg = self._load_active_session(record_crash=True)
        if session is not None:
            started_at = float(session.get("started_at", time.time()))
            elapsed = max(0, int(time.time() - started_at))
            state = "paused" if session.get("paused") else "recording"
            payload = _payload(
                state=state,
                pid=int(session["pid"]),
                started_at=started_at,
                elapsed=elapsed,
            )
            self._emit_status_payload(payload, f"{state} (pid={session['pid']}, elapsed={elapsed}s)")
            return

        if crash_msg:
            if getattr(self.args, "clear_error", False):
                self._clear_last_error()
            self._emit_status_payload(_payload(state="error", error=crash_msg), f"error: {crash_msg}")
            return

        last_err = _read_json_file(recording_last_error_path)
        if last_err and last_err.get("error"):
            err_boot = str(last_err.get("boot_id") or "")
            cur_boot = _current_boot_id()
            if (err_boot and cur_boot and err_boot != cur_boot) or getattr(self.args, "clear_error", False):
                self._clear_last_error()
                self._emit_status_payload(_payload(state="idle"), "idle")
                return
            err_msg = str(last_err["error"])
            self._emit_status_payload(_payload(state="error", error=err_msg), f"error: {err_msg}")
            return

        self._emit_status_payload(_payload(state="idle"), "idle")

    def start(self) -> None:
        try:
            with _exclusive_lock(recording_lock_path):
                self._start_locked()
        except _LockBusyError as exc:
            self._fail(str(exc), code=EXIT_CONFLICT, state="error", persist_error=False)

    def _start_locked(self) -> None:
        existing, _ = self._load_active_session(record_crash=False)
        if existing is not None:
            self._fail(
                f"a HelysIum recording is already running (pid {existing['pid']})",
                code=EXIT_CONFLICT,
                state="paused" if existing.get("paused") else "recording",
                persist_error=False,
            )

        self._clear_last_error()
        if deps.shutil.which(RECORDER) is None:
            self._fail(f"required executable '{RECORDER}' not found in PATH (needed to record the screen)")

        args = ["-w"]

        try:
            monitors = hypr.message("monitors")
        except hypr.HyprlandIPCError as exc:
            self._fail(str(exc))

        if getattr(self.args, "region", None):
            if self.args.region == "slurp":
                if deps.shutil.which("slurp") is None:
                    self._fail("required executable 'slurp' not found in PATH (needed to select a recording region)")
                slurp_proc = subprocess.run(
                    ["slurp", "-f", "%wx%h+%x+%y"],
                    text=True,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    check=False,
                )
                if slurp_proc.returncode == 1 or (slurp_proc.returncode == 0 and not slurp_proc.stdout.strip()):
                    if self.json_mode:
                        self._emit_json(_payload(state="idle", cancelled=True))
                    if self.action == "start" or self.json_mode:
                        raise SystemExit(EXIT_CANCELLED)
                    return
                if slurp_proc.returncode != 0:
                    detail = slurp_proc.stderr.strip()
                    self._fail(f"slurp failed (exit code {slurp_proc.returncode}){f': {detail}' if detail else ''}")
                region = slurp_proc.stdout.strip()
            else:
                region = self.args.region.strip()
            args += ["region", "-region", region]

            m = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", region)
            if not m:
                err_msg = f"Invalid region: {region}"
                self._save_last_error(err_msg)
                if self.json_mode:
                    self._fail(err_msg, code=EXIT_ERROR, state="error", persist_error=False)
                raise ValueError(err_msg)

            w, h, x, y = map(int, m.groups())
            r = x, y, w, h
            max_rr = 0
            for monitor in monitors:
                if self.intersects((monitor["x"], monitor["y"], monitor["width"], monitor["height"]), r):
                    rr = round(monitor["refreshRate"])
                    max_rr = max(max_rr, rr)
            args += ["-f", str(max_rr)]
        else:
            focused_monitor = hypr.get_focused_monitor(monitors)
            if focused_monitor is None:
                self._fail("no focused Hyprland monitor found to record")
            args += [
                focused_monitor["name"],
                "-f",
                str(round(focused_monitor["refreshRate"])),
            ]

        if getattr(self.args, "sound", False):
            args += ["-a", "default_output"]

        config = get_config()
        try:
            if "record" in config and "extraArgs" in config["record"]:
                args += config["record"]["extraArgs"]
        except TypeError as e:
            err_msg = f"Config option 'record.extraArgs' should be an array: {e}"
            self._save_last_error(err_msg)
            if self.json_mode:
                self._fail(err_msg, code=EXIT_ERROR, state="error", persist_error=False)
            raise ValueError(err_msg)

        recording_state_dir.mkdir(parents=True, exist_ok=True)
        session_id = f"{datetime.now().strftime('%Y%m%d_%H-%M-%S')}_{uuid.uuid4().hex[:8]}"
        temp_video = recording_state_dir / f"tmp_{session_id}.mp4"
        stderr_log = recording_state_dir / f"tmp_{session_id}.stderr.log"

        # The recorder outlives this command; capture stderr into a per-session log
        # so startup or runtime failures are surfaced instead of discarded.
        try:
            stderr_fh = stderr_log.open("wb")
        except OSError as exc:
            self._fail(f"failed to open recorder error log: {exc}")

        try:
            proc = subprocess.Popen(
                [RECORDER, *args, "-o", str(temp_video)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=stderr_fh,
                start_new_session=True,
            )
        except OSError as exc:
            stderr_fh.close()
            _unlink_quiet(stderr_log)
            self._fail(f"failed to launch {RECORDER}: {exc}")
        finally:
            stderr_fh.close()

        # Poll during startup confirmation window to detect immediate failures quickly
        deadline = time.monotonic() + STARTUP_CHECK_SECONDS
        exit_code: int | None = None
        while time.monotonic() < deadline:
            exit_code = proc.poll()
            if exit_code is not None:
                break
            time.sleep(STARTUP_POLL_INTERVAL)
        if exit_code is None:
            exit_code = proc.poll()

        if exit_code is not None:
            detail = _read_stderr_snippet(stderr_log)
            _unlink_quiet(temp_video)
            _unlink_quiet(stderr_log)
            msg = f"{RECORDER} exited immediately with code {exit_code}"
            if detail:
                msg = f"{msg}: {detail}"
            notify("Recording failed", msg)
            self._fail(msg, code=EXIT_ERROR, state="error")

        proc_info = _read_proc_info(proc.pid)
        if proc_info is None or proc_info[0] == "Z":
            detail = _read_stderr_snippet(stderr_log)
            _unlink_quiet(temp_video)
            _unlink_quiet(stderr_log)
            msg = f"{RECORDER} process (pid {proc.pid}) vanished during startup"
            if detail:
                msg = f"{msg}: {detail}"
            notify("Recording failed", msg)
            self._fail(msg, code=EXIT_ERROR, state="error")

        started_at = time.time()
        notif = notify("-p", "Recording started", "Recording...")
        if notif:
            try:
                recording_notif_path.write_text(notif, encoding="utf-8")
            except OSError:
                pass

        session_data: dict[str, Any] = {
            "pid": proc.pid,
            "proc_start_ticks": proc_info[1],
            "cmdline_exe": RECORDER,
            "temp_path": str(temp_video),
            "stderr_log": str(stderr_log),
            "started_at": started_at,
            "paused": False,
            "clipboard": bool(getattr(self.args, "clipboard", False)),
            "notif_id": notif or "",
        }
        atomic_dump(recording_session_path, session_data)

        if self.json_mode:
            self._emit_json(
                _payload(
                    state="recording",
                    pid=proc.pid,
                    started_at=started_at,
                    elapsed=0,
                )
            )

    def stop(self) -> None:
        try:
            with _exclusive_lock(recording_lock_path):
                self._stop_locked()
        except _LockBusyError as exc:
            self._fail(str(exc), code=EXIT_CONFLICT, state="error", persist_error=False)

    def _stop_locked(self) -> None:
        session, crash_msg = self._load_active_session(record_crash=True)
        if session is None:
            if crash_msg:
                self._fail(crash_msg, code=EXIT_ERROR, state="error", persist_error=False)
            self._fail("no active HelysIum recording to stop", code=EXIT_CONFLICT, state="idle", persist_error=False)

        pid = int(session["pid"])
        temp_video = Path(session.get("temp_path") or str(recording_path))
        stderr_log = session.get("stderr_log")
        notif_id = session.get("notif_id") or ""
        copy_clipboard = bool(getattr(self.args, "clipboard", False)) or bool(session.get("clipboard", False))

        # Send SIGINT to the exact tracked PID so gpu-screen-recorder finalizes the MP4 container cleanly.
        try:
            os.kill(pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        except OSError as exc:
            self._fail(f"failed to send SIGINT to recorder pid {pid}: {exc}", code=EXIT_ERROR, state="error")

        if not self._wait_for_session_exit(session, STOP_SIGINT_TIMEOUT):
            # Controlled escalation to SIGTERM after bounded SIGINT timeout
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except OSError:
                pass

            if not self._wait_for_session_exit(session, STOP_SIGTERM_TIMEOUT):
                self._fail(
                    f"timed out waiting for recorder pid {pid} to stop; temporary file was left untouched",
                    code=EXIT_ERROR,
                    state="error",
                )

        # Process is confirmed stopped; validate the temporary MP4 before moving
        if not temp_video.is_file() or temp_video.stat().st_size <= 0:
            detail = _read_stderr_snippet(stderr_log)
            _unlink_quiet(temp_video)
            _unlink_quiet(stderr_log)
            _unlink_quiet(recording_session_path)
            if notif_id:
                close_notification(str(notif_id))
            msg = f"recording stopped but no valid video file was produced ({temp_video.name})"
            if detail:
                msg = f"{msg}: {detail}"
            self._fail(msg, code=EXIT_ERROR, state="error")

        recordings_dir.mkdir(exist_ok=True, parents=True)
        new_path = _unique_output_path(recordings_dir)
        shutil.move(str(temp_video), str(new_path))

        _unlink_quiet(recording_session_path)
        _unlink_quiet(stderr_log)
        self._clear_last_error()

        # Close start notification
        if notif_id:
            close_notification(str(notif_id))
        else:
            try:
                close_notification(recording_notif_path.read_text(encoding="utf-8"))
            except OSError:
                pass

        recording = new_path.resolve()

        if copy_clipboard:
            if check_optional_binary("wl-copy", purpose="copying recording path to clipboard"):
                file_uri = recording.as_uri() + "\n"
                subprocess.run(["wl-copy", "--type", "text/uri-list"], input=file_uri.encode(), check=False)

        if self.json_mode:
            self._emit_json(_payload(state="idle", output_path=str(recording)))

        if not check_optional_binary("notify-send", purpose="recording stopped notification"):
            return

        # The action notification's lifetime is the user's interaction with it,
        # not this command's, so hand it off to a detached lightweight handler
        subprocess.Popen(
            [
                "sh",
                "-c",
                _STOPPED_NOTIF_HANDLER,
                "sh",
                str(recording),
                recording.as_uri(),
                str(recording.parent),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd="/",
        )

    def _wait_for_session_exit(self, session: dict[str, Any], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not _is_session_process_alive(session):
                return True
            time.sleep(STOP_POLL_INTERVAL)
        return not _is_session_process_alive(session)

    def pause(self) -> None:
        try:
            with _exclusive_lock(recording_lock_path):
                self._set_paused_locked(target_paused=True)
        except _LockBusyError as exc:
            self._fail(str(exc), code=EXIT_CONFLICT, state="error", persist_error=False)

    def resume(self) -> None:
        try:
            with _exclusive_lock(recording_lock_path):
                self._set_paused_locked(target_paused=False)
        except _LockBusyError as exc:
            self._fail(str(exc), code=EXIT_CONFLICT, state="error", persist_error=False)

    def _set_paused_locked(self, *, target_paused: bool) -> None:
        session, crash_msg = self._load_active_session(record_crash=True)
        if session is None:
            if crash_msg:
                self._fail(crash_msg, code=EXIT_ERROR, state="error", persist_error=False)
            action_name = "pause" if target_paused else "resume"
            self._fail(
                f"no active HelysIum recording to {action_name}",
                code=EXIT_CONFLICT,
                state="idle",
                persist_error=False,
            )

        pid = int(session["pid"])
        currently_paused = bool(session.get("paused", False))
        if currently_paused != target_paused:
            try:
                os.kill(pid, signal.SIGUSR2)
            except ProcessLookupError:
                crash = self._cleanup_stale_session(session, record_crash=True) or "recording process terminated unexpectedly"
                self._fail(crash, code=EXIT_ERROR, state="error", persist_error=False)
            except OSError as exc:
                self._fail(f"failed to signal recorder pid {pid}: {exc}", code=EXIT_ERROR, state="error")
            session["paused"] = target_paused
            atomic_dump(recording_session_path, session)

        started_at = float(session.get("started_at", time.time()))
        elapsed = max(0, int(time.time() - started_at))
        if self.json_mode:
            self._emit_json(
                _payload(
                    state="paused" if target_paused else "recording",
                    pid=pid,
                    started_at=started_at,
                    elapsed=elapsed,
                )
            )
