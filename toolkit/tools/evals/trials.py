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


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A finished child that nobody waited for still answers signal 0.
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        return True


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
    alive = _alive(driver.get("pid"))
    status = execution.get("status")
    if status in ("prepared", "running") and driver and not alive:
        # The process is gone and never closed its record.
        phase = "abandoned"
    elif status == "prepared" and alive:
        phase = "starting"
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
        "invalid_trial": execution.get("invalid_trial"),
        "cost_usd": execution.get("cost_usd"),
        "records": {name: (run / name).is_file() for name in
                    ("trial.json", "transcript.jsonl.gz", "external-result.json", "external-review.json")},
    }
    if phase in ("running", "starting"):
        out["activity"] = _activity(run)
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
    stops it once its recorded spend reaches that amount.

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
                                  "Without it the trial gets what its config and the eval declare.")
    max_cost_usd: Optional[float] = RuntimeField(default=None, description="Stop the trial once its recorded spend reaches this many dollars.")
    allow_concurrent: Optional[bool] = RuntimeField(default=False, description="Start even though another trial under the same directory is still running.")

    base_directory: str = StateField(description="Working directory")
    trial_config: Optional[str] = StateField(default=None, description="Default agent configuration for trials")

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
        config = Path(config_name) if Path(config_name).is_absolute() and not self.config \
            else inside(self.base_directory, config_name, what="config")
        if not config.is_file():
            raise ToolError(f"config {config_name!r} does not exist")
        toolkits = None
        if self.toolkits:
            toolkits = inside(self.base_directory, self.toolkits, what="toolkits")
            if not toolkits.is_file():
                raise ToolError(f"toolkits {self.toolkits!r} does not exist")
        if not self.allow_concurrent:
            busy = [shown(self.base_directory, r) for r in trials_under(run.parent)
                    if state(self.base_directory, r)["phase"] in ("running", "starting")]
            if busy:
                raise ToolError(f"a trial is still running under {shown(self.base_directory, run.parent)}: {busy}. "
                                "Wait for it, stop it, or pass allow_concurrent.")

        run.parent.mkdir(parents=True, exist_ok=True)
        manifest = prepare(str(eval_dir), str(run))
        command = launch_command(run, config, float(self.timeout_s), toolkits, self.max_cost_usd)
        with (run / LOG).open("ab") as log:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                       cwd=str(run), start_new_session=True)
        (run / DRIVER).write_text(json.dumps({
            "pid": process.pid, "launched_at": time.time(), "command": command,
            "limits": {"timeout_s": float(self.timeout_s), "max_cost_usd": self.max_cost_usd}}, indent=2))
        return ok(run=shown(self.base_directory, run), run_id=manifest["run_id"],
                  eval={"name": manifest["benchmark"]["name"], "version": manifest["benchmark"]["version"],
                        "task_sha256": manifest["task_sha256"]},
                  phase="starting", limits={"timeout_s": float(self.timeout_s), "max_cost_usd": self.max_cost_usd},
                  next="Follow it with TrialStatus. It ends as completed, failed or timed_out.")


class TrialStatus(BaseTool):
    """
    Where a trial stands: starting, running, completed, failed, timed_out, or
    abandoned (its process is gone without closing the record; StopTrial
    closes it). While it runs, the number of agents and tool calls so far and
    the time since the last tool call. Once it has ended, which records exist.

    A trial is finished when phase is completed, failed or timed_out.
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
        if current["phase"] not in ("running", "starting", "abandoned"):
            raise ToolError(f"the trial is not running (phase {current['phase']})")
        pid = _driver(run).get("pid")
        if not pid:
            raise ToolError("this trial was not started by StartTrial; stop it where it was started")
        how = "already gone"
        if _alive(pid):
            how = "interrupted"
            self._signal(pid, signal.SIGINT)
            end = time.monotonic() + max(float(self.grace_s or 0), 0.0)
            while _alive(pid) and time.monotonic() < end:
                time.sleep(0.5)
            if _alive(pid):
                how = "killed"
                self._signal(pid, signal.SIGKILL)
                end = time.monotonic() + 10
                while _alive(pid) and time.monotonic() < end:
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
        else:
            manifest["execution"]["stop_reason"] = self.reason.strip()
            write(run / "external-run.json", manifest)
        return ok(stopped=how, **state(self.base_directory, run))

    @staticmethod
    def _signal(pid: int, sig: int) -> None:
        # The trial was started in its own session, so the group is its own.
        try:
            os.killpg(os.getpgid(pid), sig) if sig == signal.SIGKILL else os.kill(pid, sig)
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
