"""Start a trial of an eval, follow it, stop it, list them."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from orchestral.tools.base.field_utils import RuntimeField, StateField
from orchestral.tools.base.tool import BaseTool

from .common import ToolError, inside, ok, run_dir, run_tool, shown

DRIVER = "driver.json"
LOG = "driver.log"
RESULT = "driver-result.json"


UNKNOWN = "?"


def _started(pid: int) -> str | None:
    """When the process with this pid started, as the system reports it: None
    if there is no such process, UNKNOWN if the system could not be asked.

    Asked in one fixed locale and time zone, so the answer for one process is
    the same whatever environment the asking process runs in.
    """
    try:
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10,
                           env={**os.environ, "LC_ALL": "C", "LANG": "C", "TZ": "UTC"})
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    if r.returncode not in (0, 1):
        return UNKNOWN
    return r.stdout.strip() or None


def _alive(driver: dict) -> bool:
    """Whether the process this trial was started as is still running.

    A pid alone does not say so: once the process is gone the system can give
    its number to another. The start time recorded at launch must match.
    """
    pid = driver.get("pid")
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    # A finished child that nobody waited for still answers signal 0.
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done != 0:
            return False
    except ChildProcessError:
        pass
    started = _started(pid)
    if started is None:
        return False
    # Where the start time cannot be read, a process with this pid exists and
    # is taken for the trial: calling a live trial dead lets a second one start.
    return started == UNKNOWN or driver.get("started") in (None, started)


def _driver(run: Path) -> dict:
    try:
        return json.loads((run / DRIVER).read_text())
    except (OSError, ValueError):
        return {}


def _tail(path: Path, lines: int) -> list[str]:
    if lines <= 0 or not path.is_file():
        return []
    # A log line can be thousands of characters (a warning that lists every tool).
    return [line if len(line) <= 400 else line[:400] + f"... [{len(line) - 400} more characters]"
            for line in path.read_text(errors="replace").splitlines()[-lines:]]


def state(base_directory: str, run: Path, log_lines: int = 0) -> dict:
    """What is known about a trial now, from its records and its process."""
    from toolbench.external import read
    manifest = read(run / "external-run.json")
    execution = manifest.get("execution") or {}
    driver = _driver(run)
    alive = _alive(driver)
    status = execution.get("status")
    launching = driver.get("pid") is None and time.time() - (driver.get("launched_at") or 0) < 60
    if status == "prepared" and (alive or (driver and launching)):
        phase = "starting"
    elif status in ("prepared", "running") and driver and not alive:
        # The process is gone and never closed its record.
        phase = "abandoned"
    else:
        phase = status
    started = execution.get("started_at") or driver.get("launched_at")
    ended = execution.get("ended_at")
    out = {
        "run": shown(base_directory, run), "run_id": manifest.get("run_id"),
        "eval": {"name": manifest["benchmark"].get("name"), "version": manifest["benchmark"].get("version"),
                 "task_sha256": manifest.get("task_sha256")},
        "phase": phase, "process_alive": alive,
        "elapsed_s": round((ended or time.time()) - started, 1) if started else None,
        "limits": execution.get("limits") or driver.get("limits"),
        "error": execution.get("error"), "stopped_by": execution.get("stopped_by"),
        "stop_reason": execution.get("stop_reason"),
        # A lock with no process behind it is left over; StopTrial clears it.
        "locked": (run / ".execution-lock").exists(),
        "cost_limit_enforced": execution.get("cost_limit_enforced"),
        "cost_limit_basis": execution.get("cost_limit_basis"),
        "invalid_trial": execution.get("invalid_trial"),
        # A trial of source that was not one committed state cannot be named or repeated.
        "source_warnings": _source_warnings(execution.get("toolkits") or {}),
        "cost_usd": execution.get("cost_usd"),
        "records": {name: (run / name).is_file() for name in
                    ("trial.json", "transcript.jsonl.gz", "external-result.json", "external-review.json")},
    }
    if phase in ("running", "starting"):
        out["activity"] = _activity(run)
    if phase == "abandoned":
        out["error"] = out["error"] or ("The trial's process ended without closing its record; "
                                        "the log tail says why. StopTrial closes the record.")
        log_lines = max(log_lines, 8)
    if log_lines:
        out["log_tail"] = _tail(run / LOG, log_lines)
    return out


def _activity(run: Path) -> dict:
    """Agents and tool calls so far, counted from the native session while it is written."""
    agents, calls, last = 0, 0, None
    for native in ("hylo-native", "conjure-native"):
        for log in (run / native / "sessions").glob("*/agents/*.jsonl"):
            agents += 1
            try:
                with log.open(errors="replace") as fh:
                    for line in fh:
                        if '"tool_calls"' not in line:
                            continue
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        calls += len(event.get("tool_calls") or [])
                        last = max(last or 0, event.get("ts") or 0)
            except OSError:
                continue
    return {"agents": agents, "tool_calls": calls,
            "seconds_since_last_tool_call": round(time.time() - last, 1) if last else None}


def _source_warnings(toolkits: dict) -> list[str]:
    out = []
    for name, identity in sorted(toolkits.items()):
        if not isinstance(identity, dict) or not identity.get("linked"):
            continue
        if identity.get("changed_during_run"):
            out.append(f"{name}: its source changed while the trial ran")
        elif (identity.get("source") or {}).get("dirty"):
            out.append(f"{name}: its source had uncommitted changes")
    return out


def launch_command(run: Path, config: Path, timeout_s: float, toolkits: Path | None,
                   max_cost_usd: float | None) -> list[str]:
    """The process that runs one trial: Toolbench's Hylo adapter on a prepared run."""
    command = [sys.executable, "-m", "toolbench.cli", "external", "hylo", str(run),
               "--config", str(config), "--timeout", str(timeout_s)]
    if toolkits is not None:
        command += ["--toolbase-profile", str(toolkits)]
    if max_cost_usd is not None:
        command += ["--max-cost-usd", str(float(max_cost_usd))]
    return command


def trials_under(directory: Path) -> list[Path]:
    from toolbench.compare import runs_under
    return runs_under(directory) if directory.is_dir() else []


class StartTrial(BaseTool):
    """
    Start one trial of an eval and return at once.

    A trial runs the eval's task from a fresh workspace, with the agent
    configuration in `config` and, when `toolkits` is given, exactly the
    toolkit versions that loadout file pins. The trial sees the task and the
    eval's seed files; it does not see the eval's expectations. Everything it
    does is recorded in the run directory.

    The eval is fixed and the system under test is what you pass here: to try
    a changed toolkit, start a new trial of the same eval with a loadout that
    pins the new version. Serve a linked source checkout from a committed,
    clean state, so the record names what ran.

    `timeout_s` is required: say how long this trial may take. `max_cost_usd`
    stops it once its spend reaches that amount; an agent a subscription pays
    for is counted at what its tokens would cost at API prices. Where a
    session has set the trial agent and the toolkits for trials, leave
    `config` and `toolkits` out.

    A trial takes minutes to hours. Follow it with TrialStatus; do not wait
    in a loop of short polls. Only one trial runs at a time under one trials
    directory unless `allow_concurrent` is set, because trials are heavy.

    Returns the run directory and its identity.
    """

    eval_dir: str = RuntimeField(description="The eval's directory, relative to the working directory.")
    run: str = RuntimeField(description="New directory for this trial, e.g. 'trials/scalar_width/dev-1'. It must not exist and must be outside the eval.")
    config: Optional[str] = RuntimeField(
        default=None, description="Agent configuration file for the trial (a Hylo config: root engine and model, agents, limits). "
                                  "Defaults to the configured trial_config.")
    timeout_s: float = RuntimeField(description="Wall-clock limit for the trial, in seconds.")
    toolkits: Optional[str] = RuntimeField(
        default=None, description="A Toolbase loadout file pinning the toolkit versions to serve the trial: the system under test. "
                                  "Without it the trial gets the session's default for trials if one is set, else what its config and the eval declare.")
    max_cost_usd: Optional[float] = RuntimeField(default=None, description="Stop the trial once its spend reaches this many dollars (at API prices for an agent a subscription pays for).")
    allow_concurrent: Optional[bool] = RuntimeField(default=False, description="Start even though another trial under the same directory is still running.")

    base_directory: str = StateField(description="Working directory")
    trial_config: Optional[str] = StateField(default=None, description="Default agent configuration for trials")
    trial_toolkits: Optional[str] = StateField(default=None, description="Default loadout file a trial is served")
    trial_workspace_files: Optional[str] = StateField(
        default=None, description="Directory copied into every trial's workspace before it starts")

    def _run(self) -> str:
        return run_tool(self._start)

    def _start(self) -> str:
        from toolbench.external import prepare
        eval_dir = inside(self.base_directory, self.eval_dir, what="eval_dir")
        if not (eval_dir / "benchmark.yaml").is_file():
            raise ToolError(f"{self.eval_dir!r} holds no eval (no benchmark.yaml)")
        run = inside(self.base_directory, self.run, what="run")
        if run.exists():
            raise ToolError(f"{self.run!r} already exists; a trial gets a new directory")
        if not self.timeout_s or self.timeout_s <= 0:
            raise ToolError("timeout_s must be a positive number of seconds")
        if self.max_cost_usd is not None and self.max_cost_usd <= 0:
            raise ToolError("max_cost_usd must be positive")
        config_name = self.config or self.trial_config
        if not config_name:
            raise ToolError("config is required: no default trial_config is set")
        # The operator's default may sit outside the working directory; one an agent names may not.
        operator_config = Path(config_name).expanduser()
        config = operator_config.resolve() if operator_config.is_absolute() and not self.config \
            else inside(self.base_directory, config_name, what="config")
        if not config.is_file():
            raise ToolError(f"config {config_name!r} does not exist")
        toolkits = None
        if self.toolkits:
            toolkits = inside(self.base_directory, self.toolkits, what="toolkits")
            if not toolkits.is_file():
                raise ToolError(f"toolkits {self.toolkits!r} does not exist")
        elif self.trial_toolkits:
            # Set by the operator, like trial_config, so it may sit outside the working directory.
            toolkits = Path(self.trial_toolkits).expanduser().resolve()
            if not toolkits.is_file():
                raise ToolError(f"the configured trial_toolkits {self.trial_toolkits!r} does not exist")
        if not self.allow_concurrent:
            busy = [shown(self.base_directory, r) for r in trials_under(run.parent)
                    if state(self.base_directory, r)["phase"] in ("running", "starting")]
            if busy:
                raise ToolError(f"a trial is still running under {shown(self.base_directory, run.parent)}: {busy}. "
                                "Wait for it, stop it, or pass allow_concurrent.")

        import shutil
        source, operator_files = None, []
        if self.trial_workspace_files:
            # Set by the operator, like trial_config, so it may sit outside the working directory.
            source = Path(self.trial_workspace_files).expanduser()
            if not source.is_dir():
                raise ToolError(f"trial_workspace_files {str(source)!r} is not a directory")
            operator_files = sorted(str(Path(d, f).relative_to(source))
                                    for d, _, files in os.walk(source, followlinks=True) for f in files)
        run.parent.mkdir(parents=True, exist_ok=True)
        manifest = prepare(str(eval_dir), str(run))
        if source is not None:
            # The eval's seed files are part of the task and are verified before the trial runs,
            # so an operator file may be added beside them and never put in place of one.
            taken = [f for f in operator_files if (run / "workspace" / f).exists()]
            try:
                if taken:
                    raise ToolError(f"trial_workspace_files holds {taken[0]!r}, which the eval already seeds; "
                                    "an operator file cannot replace a seed file")
                shutil.copytree(source, run / "workspace", dirs_exist_ok=True)
            except (OSError, shutil.Error, ToolError) as exc:
                shutil.rmtree(run, ignore_errors=True)
                if isinstance(exc, ToolError):
                    raise
                raise ToolError(f"trial_workspace_files could not be copied: {exc}") from exc
        command = launch_command(run, config, float(self.timeout_s), toolkits, self.max_cost_usd)
        driver = {"pid": None, "launched_at": time.time(), "command": command,
                  "limits": {"timeout_s": float(self.timeout_s), "max_cost_usd": self.max_cost_usd},
                  "operator_workspace_files": operator_files}
        # Written before the process exists, so a second StartTrial sees this one from the start.
        (run / DRIVER).write_text(json.dumps(driver, indent=2))
        try:
            # The adapter prints its result (with the grade, when the eval has a rubric) on standard
            # output; that is kept apart from the log, which TrialStatus can show to anyone.
            with (run / LOG).open("ab") as log, (run / RESULT).open("ab") as result:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=result, stderr=log,
                                           cwd=str(run), start_new_session=True)
        except OSError as exc:
            # Nothing ran; a prepared run that can never start is only in the way.
            shutil.rmtree(run, ignore_errors=True)
            raise ToolError(f"the trial process could not be started: {exc}") from exc
        started = _started(process.pid)
        driver.update(pid=process.pid, started=None if started == UNKNOWN else started)
        (run / DRIVER).write_text(json.dumps(driver, indent=2))
        return ok(run=shown(self.base_directory, run), run_id=manifest["run_id"],
                  eval={"name": manifest["benchmark"]["name"], "version": manifest["benchmark"]["version"],
                        "task_sha256": manifest["task_sha256"]},
                  phase="starting", limits={"timeout_s": float(self.timeout_s), "max_cost_usd": self.max_cost_usd},
                  next="Follow it with TrialStatus. It ends as completed, failed or timed_out; "
                       "abandoned means its process died, and the log tail says why.")


class TrialStatus(BaseTool):
    """
    Where a trial stands: starting, running, completed, failed, timed_out, or
    abandoned (its process is gone without closing the record; StopTrial
    closes it). While it runs, the number of agents and tool calls so far and
    the time since the last tool call. Once it has ended, which records exist.

    A trial is finished when phase is completed, failed or timed_out. An
    abandoned trial is over too: its error and log tail say what happened.
    `wait_s` waits up to that long for it to finish before answering, which
    is the way to wait: one call with a long wait, not many short ones.
    """

    run: str = RuntimeField(description="The trial's run directory.")
    wait_s: Optional[float] = RuntimeField(default=0, description="Wait up to this many seconds for the trial to finish (at most 1500).")
    log_tail_lines: Optional[int] = RuntimeField(default=0, description="Also return this many last lines of the driver log.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        def body():
            run = run_dir(self.base_directory, self.run)
            deadline = time.monotonic() + min(max(float(self.wait_s or 0), 0.0), 1500.0)
            while True:
                current = state(self.base_directory, run, int(self.log_tail_lines or 0))
                if current["phase"] not in ("running", "starting") or time.monotonic() >= deadline:
                    return ok(**current)
                time.sleep(min(5.0, max(0.1, deadline - time.monotonic())))
        return run_tool(body)


class StopTrial(BaseTool):
    """
    Stop a running trial that this toolkit started, and close its record.

    The trial is interrupted so that it can shut its agents down and write
    its records; if it does not end within the grace period it is killed and
    its record is closed as failed. A stopped trial can still be read and
    reviewed. It cannot be resumed: start a new one.

    Use it also on an abandoned trial, or on one whose process is gone but
    which is still locked, to close its record so it can be read and reviewed.
    """

    run: str = RuntimeField(description="The trial's run directory.")
    reason: str = RuntimeField(description="Why it is stopped; kept in the record.")
    grace_s: Optional[float] = RuntimeField(default=60, description="Seconds to let it shut down before killing it.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        return run_tool(self._stop)

    def _stop(self) -> str:
        from toolbench.external_hylo import mark_abandoned
        run = run_dir(self.base_directory, self.run)
        if not (self.reason or "").strip():
            raise ToolError("reason is required")
        current = state(self.base_directory, run)
        driver = _driver(run)
        stale_lock = current["locked"] and not current["process_alive"]
        if current["phase"] not in ("running", "starting", "abandoned") and not stale_lock:
            raise ToolError(f"the trial is not running (phase {current['phase']})")
        if not driver:
            raise ToolError("this trial was not started by StartTrial; stop it where it was started")
        pid = driver.get("pid")
        how = "already gone"
        # Only the process this trial was started as is ever signalled (_alive checks its start time).
        if _alive(driver):
            how = "interrupted"
            self._signal(pid, signal.SIGINT)
            end = time.monotonic() + max(float(self.grace_s or 0), 0.0)
            while _alive(driver) and time.monotonic() < end:
                time.sleep(0.5)
            if _alive(driver):
                how = "killed"
                self._signal(pid, signal.SIGKILL)
                end = time.monotonic() + 10
                while _alive(driver) and time.monotonic() < end:
                    time.sleep(0.2)
        from toolbench.external import read, write
        manifest = read(run / "external-run.json")
        status = manifest["execution"].get("status")
        if status == "running":
            mark_abandoned(run, f"Stopped: {self.reason.strip()}")
        elif status == "prepared":
            # It never reached the adapter; close it so it is not mistaken for one that can start.
            manifest["execution"].update(status="failed", error=f"Stopped before starting: {self.reason.strip()}",
                                         ended_at=time.time(), abandoned=True)
            write(run / "external-run.json", manifest)
            try:
                (run / ".execution-lock").rmdir()
            except OSError:
                pass
        elif status != "completed":
            # A trial that completed and left only its lock behind was not stopped by anyone.
            manifest["execution"]["stop_reason"] = self.reason.strip()
            write(run / "external-run.json", manifest)
        if not _alive(driver):
            # The process can die after its last status and before it releases the lock.
            try:
                (run / ".execution-lock").rmdir()
            except OSError:
                pass
        if not (run / "trial.json").is_file():
            try:
                from toolbench.external_record import write_records
                write_records(run)
            except (ValueError, OSError):
                pass
        return ok(stopped=how, **state(self.base_directory, run))

    @staticmethod
    def _signal(pid: int, sig: int) -> None:
        """Interrupt the trial's process, or kill its whole group (it was started in its own
        session, so the group holds the trial and what it started, and nothing else)."""
        try:
            if sig == signal.SIGKILL:
                group = os.getpgid(pid)
                if group == pid:
                    os.killpg(group, sig)
                else:
                    os.kill(pid, sig)
            else:
                os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


class ListTrials(BaseTool):
    """
    The trials directly under a directory, in order of start: each one's
    phase, eval and version, time taken, cost, and whether it has a review.
    """

    under: str = RuntimeField(description="Directory holding run directories, e.g. 'trials/scalar_width'.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        def body():
            directory = inside(self.base_directory, self.under, what="under")
            if not directory.is_dir():
                raise ToolError(f"{self.under!r} is not a directory")
            rows = []
            for run in trials_under(directory):
                s = state(self.base_directory, run)
                rows.append({"run": s["run"], "phase": s["phase"], "eval": s["eval"], "elapsed_s": s["elapsed_s"],
                             "cost_usd": s["cost_usd"], "reviewed": s["records"]["external-review.json"],
                             "error": s["error"]})
            return ok(under=shown(self.base_directory, directory), trials=rows)
        return run_tool(body)
