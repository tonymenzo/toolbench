"""Optional Hylo adapter: one Hylo root workflow as a trial.

Hylo is imported only when a trial is executed. Before its 0.3.0 the package
was named Conjure; ``toolbench external conjure`` runs the same adapter on that
package, with its names for the native session directory and the benchmark
block (see :data:`CONJURE`).

A benchmark can declare what a Hylo trial of it needs in a ``hylo:`` block of
its benchmark.yaml (paths relative to that yaml):

    hylo:
      runtime: hylo-runtime.yaml           # mapping layered over the operator config
      toolbase:
        loadout: my-loadout                # served to the root, pinned per trial
        profile: toolbase-loadout.yaml     # the loadout file (with its versions: pins)
      preflight:
        module: preflight.py               # check(config: dict, run: Path, params: dict) -> dict
        params: {...}
      deliverable: results/answer.json     # optional: one reminder if the root stops before it exists

Before any model call the adapter layers the runtime overlay, writes a
trial-local Toolbase project (run/.toolbase: the profile, serve.yaml making it
the active loadout) and runs from the run directory, so Toolbase serves exactly
the pinned versions -- Toolbase resolves version pins from the project it finds
above the working directory, not from the project Hylo is given. It then runs
the benchmark's preflight and writes run/preflight.json. A failed preflight
ends the trial before the model is called; its execution is recorded as failed
with ``invalid_trial: true`` (a provisioning problem, not an agent result).

What is under test can also come from the operator rather than the benchmark:
``profile`` (``--toolbase-profile``) is a loadout file used in place of the
benchmark's, so one task can be run on successive versions of a toolkit without
the task changing. A variant with no system prompt leaves the root's role
prompt to the operator's configuration (recorded with its digest), for a system
whose own prompt is part of what is tested. ``max_cost_usd`` (spend, or for an
engine a subscription pays for, its tokens at API prices) stops the trial
once the session's recorded spend reaches it.

After the run the adapter records which source each served toolkit came from
(``toolbench.toolkit_identity``) and writes the trial record (``trial.json``)
and its transcript (``transcript.jsonl.gz``) from the native session; see
``toolbench.external_record``.
"""
from __future__ import annotations

import importlib
import importlib.util
import math
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

from toolbench.external import digest, now, read, verify, write


@dataclass(frozen=True)
class Flavor:
    """The names one generation of the runtime uses."""
    name: str          # the Python package, the benchmark block and the engine id
    native: str        # directory of the native session under the run
    scratch: str       # directory an agent's sandbox gets for overflowing tool output
    title: str

    @property
    def config_file(self) -> str:
        return f"{self.name}-config.json"

    @property
    def version_key(self) -> str:
        return f"{self.name}_version"

    @property
    def applied_key(self) -> str:
        return f"benchmark_{self.name}"

    @property
    def adapter(self) -> str:
        return f"{self.name}_adapter"

    def module(self, name: str = ""):
        return importlib.import_module(self.name + (f".{name}" if name else ""))


HYLO = Flavor(name="hylo", native="hylo-native", scratch=".hylo", title="Hylo")
CONJURE = Flavor(name="conjure", native="conjure-native", scratch=".conjure", title="Conjure")
FLAVORS = (HYLO, CONJURE)


def flavor_of(run: Path) -> Flavor:
    """The flavor a run was executed with, from its record; Hylo when it has not run."""
    try:
        engine = (read(Path(run) / "external-run.json").get("execution") or {}).get("engine")
    except (OSError, ValueError):
        engine = None
    for flavor in FLAVORS:
        if engine == flavor.name or (engine is None and (Path(run) / flavor.native).is_dir()):
            return flavor
    return HYLO


def execute(run_dir, config_path, *, timeout=3600., builder=None, preflight_only=False,
            flavor: Flavor = HYLO, profile=None, loadout=None, max_cost_usd=None):
    lock = Path(run_dir).resolve() / ".execution-lock"
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError("An execution already holds this run") from exc
    cwd = os.getcwd()
    try:
        return _execute(run_dir, config_path, timeout=timeout, builder=builder,
                        preflight_only=preflight_only, flavor=flavor, profile=profile,
                        loadout=loadout, max_cost_usd=max_cost_usd)
    finally:
        os.chdir(cwd)
        lock.rmdir()


def _cwds():
    """pid -> working directory for this user's processes (Linux /proc, else lsof)."""
    out = {}
    if Path("/proc/self/cwd").exists():
        for d in Path("/proc").iterdir():
            if d.name.isdigit():
                try:
                    out[int(d.name)] = os.readlink(d / "cwd")
                except OSError:
                    pass
        return out
    r = subprocess.run(["lsof", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fpn"],
                       capture_output=True, text=True, timeout=30)
    pid = None
    for line in r.stdout.splitlines():
        if line[:1] == "p":
            pid = int(line[1:])
        elif line[:1] == "n" and pid is not None:
            out[pid] = line[1:]
    return out


def reap(folder, grace=5.):
    """Stop processes the agents left running inside folder (e.g. backgrounded
    jobs), so they cannot mutate the submission while it is graded."""
    root = os.path.realpath(folder)
    spared = {os.getpid(), os.getppid()}

    def stray():
        return [pid for pid, cwd in _cwds().items() if pid not in spared
                and (cwd == root or cwd.startswith(root + os.sep))]

    found = stray()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in stray():
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        end = time.monotonic() + grace
        while stray() and time.monotonic() < end:
            time.sleep(.2)
    return sorted(found)


def _overlay(data, path, flavor: Flavor = HYLO):
    """Layer the benchmark's runtime mapping over the operator config, section by section."""
    overlay = yaml.safe_load(Path(path).read_text()) or {}
    if not isinstance(overlay, dict):
        raise ValueError(f"Benchmark {flavor.name} runtime overlay must be a mapping")
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(data.get(key, {}), dict):
            data.setdefault(key, {}).update(value)
        else:
            data[key] = value
    return digest(Path(path))


def _provision_toolbase(data, run, spec):
    """A trial-local Toolbase project whose active loadout is the benchmark's pinned profile."""
    name, profile = spec["loadout"], Path(spec["profile"])
    target = run / ".toolbase"
    (target / "loadouts").mkdir(parents=True, exist_ok=True)
    files = {target / "loadouts" / f"{name}.yaml": profile.read_text(),
             target / "serve.yaml": f"default:\n  loadout: {name}\n",
             target / "manifest.yaml": "schema_version: 1\ntoolkits: []\n"}
    for path, text in files.items():
        if path.exists() and path.read_text() != text:
            raise ValueError(f"Trial-local Toolbase project changed: {path.name}")
        path.write_text(text)
    tb = data.setdefault("toolbase", {})
    tb["project_root"] = str(run)
    tb["loadout"] = name
    root = data.setdefault("root", {})
    root.pop("toolkits", None)  # never inherit an unrelated broad grant
    root["toolbase_loadout"] = name
    return {"loadout": name, "profile_sha256": digest(profile)}


def _preflight(data, run, spec, flavor: Flavor = HYLO):
    module_path = Path(spec["module"])
    sys.path.insert(0, str(module_path.parent))
    try:
        mod_spec = importlib.util.spec_from_file_location(
            f"benchmark_{flavor.name}_preflight", module_path)
        module = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(module)
        report = module.check(data, run, dict(spec.get("params") or {}))
    finally:
        if sys.path and sys.path[0] == str(module_path.parent):
            sys.path.pop(0)
    if not isinstance(report, dict) or report.get("status") != "passed":
        raise ValueError("Preflight did not pass")
    report["module_sha256"] = digest(module_path)
    return report


def benchmark_block(benchmark, flavor: Flavor) -> dict:
    """The benchmark's declared requirements for this flavor.

    A Hylo trial also reads a ``conjure:`` block, so a benchmark written
    before the rename runs unchanged; declaring both is refused as ambiguous.
    """
    cfg = benchmark.cfg
    if flavor is HYLO and cfg.get("hylo") and cfg.get("conjure"):
        raise ValueError("benchmark declares both `hylo:` and `conjure:`; keep one")
    if flavor is HYLO:
        return cfg.get("hylo") or cfg.get("conjure") or {}
    return cfg.get(flavor.name) or {}


def _operator_toolbase(profile, loadout) -> dict:
    """The operator's loadout file as a toolbase spec, named after the file unless a name is given."""
    path = Path(profile).resolve()
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise ValueError("Toolbase profile must be a mapping")
    return {"loadout": str(loadout or path.stem), "profile": str(path)}


def _spend(runtime):
    """What the session has cost so far, for the cost limit, and on what basis.

    An engine a subscription pays for bills nothing, so its spend is always
    zero and no limit on spend would ever stop it. Such an engine is counted
    at what its tokens would cost at API prices, where it reports that; the
    limit then bounds the work done, whoever pays. Returns ``(dollars,
    "spend" | "api_equivalent")``, or ``(None, None)`` when nothing can be read.
    """
    try:
        agents = [addr for addr, _ in runtime.costs_by_agent()]
        total, basis = 0.0, "spend"
        for addr in agents:
            engine = getattr(getattr(runtime.record_for(addr), "agent", None), "engine", None)
            billed = float(getattr(engine, "cost", lambda: 0.0)() or 0.0)
            equivalent = getattr(engine, "api_equivalent_cost", None)
            priced = float(equivalent() or 0.0) if callable(equivalent) else 0.0
            if priced > billed:
                basis = "api_equivalent"
            total += max(billed, priced)
        return total, basis
    except Exception:
        try:
            return float(runtime.total_cost()), "spend"
        except Exception:
            return None, None


def mark_abandoned(run_dir, reason="Execution stopped before the adapter finished") -> dict:
    """Close the record of a run whose adapter process is gone.

    A process killed outright leaves its run ``running`` and locked. This
    records it as failed, releases the lock and builds what records the native
    session allows. It refuses a run that is not ``running``; the caller is
    responsible for knowing the process has ended.
    """
    run = Path(run_dir).resolve()
    manifest = read(run / "external-run.json")
    execution = manifest["execution"]
    if execution.get("status") != "running":
        raise ValueError(f"Run is not running (status {execution.get('status')!r})")
    flavor = flavor_of(run)
    execution.update(status="failed", error=reason, ended_at=now(), abandoned=True,
                     native_traces=flavor.native, status_source=flavor.adapter)
    write(run / "external-run.json", manifest)
    try:
        (run / ".execution-lock").rmdir()
    except OSError:
        pass
    try:
        from toolbench.external_record import relocate_tool_output, write_records
        relocate_tool_output(run, flavor)
        write_records(run)
    except Exception as exc:
        manifest["execution"]["records_error"] = f"{type(exc).__name__}: {exc}"
        write(run / "external-run.json", manifest)
    return manifest


def _execute(run_dir, config_path, *, timeout=3600., builder=None, preflight_only=False,
             flavor: Flavor = HYLO, profile=None, loadout=None, max_cost_usd=None):
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Timeout must be finite and positive")
    if max_cost_usd is not None and (not math.isfinite(max_cost_usd) or max_cost_usd <= 0):
        raise ValueError("Cost limit must be finite and positive")
    run = Path(run_dir).resolve()
    manifest = read(run / "external-run.json")
    benchmark, _ = verify(run, manifest)
    if manifest["execution"]["status"] != "prepared":
        raise ValueError("Run has already started; prepare a new run for retries")
    data = yaml.safe_load(Path(config_path).read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{flavor.title} configuration must be a mapping")
    spec = dict(benchmark_block(benchmark, flavor))
    applied = {}
    if profile is not None:
        # The operator's loadout replaces the benchmark's: the system under
        # test is theirs to choose, and the task stays what it was.
        spec["toolbase"] = _operator_toolbase(profile, loadout)
    elif loadout is not None:
        raise ValueError("A loadout name needs the profile file it names")
    if spec.get("runtime"):
        applied["runtime_sha256"] = _overlay(data, spec["runtime"], flavor)
    if spec.get("toolbase"):
        applied["toolbase"] = _provision_toolbase(data, run, spec["toolbase"])
        applied["toolbase"]["declared_by"] = "operator" if profile is not None else "benchmark"
    # Toolbase resolves version pins from the project above the working
    # directory; run from the trial so it finds the one provisioned above.
    os.chdir(run)
    if spec.get("preflight"):
        try:
            report = _preflight(data, run, spec["preflight"], flavor)
            write(run / "preflight.json", report)
            applied["preflight"] = "passed"
        except Exception as exc:
            write(run / "preflight.json", {"status": "failed", "error_type": type(exc).__name__,
                                           "error": str(exc)})
            if preflight_only:
                raise
            manifest["execution"].update(
                status="failed", engine=flavor.name, invalid_trial=True,
                error=f"Preflight failed: {type(exc).__name__}: {exc}",
                started_at=now(), ended_at=now(), status_source=flavor.adapter,
                **{flavor.applied_key: applied})
            write(run / "external-run.json", manifest)
            return manifest
    if preflight_only:
        return (read(run / "preflight.json") if (run / "preflight.json").exists()
                else {"status": "no_preflight"})
    # The pinned toolkits' sources before any model call, to tell afterwards
    # whether a linked checkout changed under the trial.
    try:
        from toolbench.toolkit_identity import identities, pinned_versions
        toolkits_before = identities(pinned_versions(run))
    except Exception:
        identities, toolkits_before = (lambda versions: {}), None

    package = flavor.module()
    config_module = flavor.module("config")
    build_runtime = flavor.module("runner").build_runtime
    EventLog = flavor.module("event_log").EventLog

    prompts = read(run / "prompts.json")
    root = data.setdefault("root", {})
    if root.get("engine", "auto") == "auto":
        raise ValueError(f"Pin the {flavor.title} root engine explicitly")
    # Benchmark prompts are authoritative. Workflow instructions belong in the
    # benchmark variant, not an unrecorded replacement prompt in adapter config.
    # A variant with no system prompt tests a system that brings its own: the
    # configured role prompt stays, and its digest is recorded.
    if prompts["system"].strip():
        root["role_prompt"] = prompts["system"]
        role_prompt = {"source": "benchmark"}
    else:
        import hashlib
        role_prompt = {"source": "config", "sha256": hashlib.sha256(
            str(root.get("role_prompt") or "").encode()).hexdigest()}
    root["sandbox_dir"] = str(run / "workspace")
    runtime_cfg = data.setdefault("runtime", {})
    runtime_cfg["store_dir"] = str(run / flavor.native)
    runtime_cfg.setdefault("auto_approve", True)
    data["mode"] = "one-shot"
    data["initial_task"] = prompts["user"]
    # Let agents see the trial's wall clock: blocking waits are clipped to it,
    # leaving a margin to deliver before the harness stops.
    if "wall_clock_s" in config_module.RuntimeConfig.model_fields:
        runtime_cfg.setdefault("wall_clock_s", max(timeout - min(300., .1 * timeout), .5 * timeout))
    cfg = config_module.load_config_from_mapping(data)
    # Snapshot effective configuration; API keys belong in environment variables.
    write(run / flavor.config_file, cfg.model_dump())
    from toolbench.external_record import toolbench_identity
    manifest["execution"].update(
        status="running", engine=flavor.name,
        models={"root": cfg.root.model, "llm": cfg.root.llm},
        config_sha256=digest(run / flavor.config_file), started_at=now(),
        role_prompt=role_prompt, limits={"timeout_s": timeout, "max_cost_usd": max_cost_usd},
        toolbench=toolbench_identity(),
        **{flavor.version_key: package.__version__, flavor.applied_key: applied})
    write(run / "external-run.json", manifest)

    runtime = None
    logs = []
    status = "failed"
    error = None
    # One layout whichever way the trial is launched: the session's journal
    # and manifest, and one event log per agent beside them, as the runtime's
    # own sessions (and so its web launcher) write them.
    session = run / flavor.native / "sessions" / manifest["run_id"]

    def listen(record):
        folder = session / "agents"
        folder.mkdir(parents=True, exist_ok=True)
        record.event_log = EventLog(folder / (record.addr.id + ".jsonl"))
        logs.append(record.event_log)
        if record.parent is not None:
            make_system_prompt_event = flavor.module("events").make_system_prompt_event
            record.event_log.emit(make_system_prompt_event(
                text=record.spec.role_prompt or "", label=record.spec.label or record.addr.label))

    try:
        runtime, addr = (builder or build_runtime)(
            cfg, session_id=manifest["run_id"], spawn_listener=listen,
            event_log_router=lambda record: record.event_log, stream=True)
        if builder is None:
            write_manifest = flavor.module("provenance").write_manifest
            write_manifest(Path(runtime.session_dir or session), name=manifest["run_id"],
                           config=cfg, runtime=runtime)
        # Now that the session says what it is served, take the sources of
        # those toolkits too, pinned or not; still before any model call.
        try:
            from toolbench.toolkit_identity import served_versions
            served = served_versions(run, flavor)
            if served:
                toolkits_before = {**(toolkits_before or {}), **identities(served)}
        except Exception:
            pass
        runtime.send_external(to=addr, body=prompts["user"])
        seq = runtime.record_for(addr).inbox.latest_seq()
        deadline = time.monotonic() + timeout
        # A root that ends its turn before the benchmark's declared deliverable
        # exists (e.g. it announced a step and stopped) gets one reminder.
        deliverable = spec.get("deliverable")
        nudges = []
        cost_checked, cost_seen = 0.0, False
        while time.monotonic() < deadline:
            record = runtime.record_for(addr)
            if record.status in {"error", "terminated"}:
                break
            if max_cost_usd is not None and time.monotonic() - cost_checked > 5.0:
                cost_checked = time.monotonic()
                spent, basis = _spend(runtime)
                cost_seen = cost_seen or bool(spent)
                if spent is not None and spent >= max_cost_usd:
                    priced = " at API prices" if basis == "api_equivalent" else ""
                    error = f"Cost limit reached: ${spent:.2f}{priced} of ${max_cost_usd:.2f}"
                    manifest["execution"]["stopped_by"] = "cost_limit"
                    break
            if runtime.wait_for_idle(addr, seq, timeout_s=min(.25, max(.001, deadline - time.monotonic()))):
                if runtime.record_for(addr).status != "idle":
                    break
                if deliverable and not nudges and not (run / "workspace" / deliverable).exists():
                    nudges.append(now())
                    runtime.send_external(
                        to=addr, body=f"Your turn ended, but {deliverable} does not exist yet. "
                                      "Continue the task, or report why it cannot be completed.")
                    seq = runtime.record_for(addr).inbox.latest_seq()
                    continue
                status = "completed"
                break
        else:
            status = "timed_out"
        if nudges:
            manifest["execution"]["completion_nudges"] = nudges
        if max_cost_usd is not None:
            # A session whose engines report neither spend nor what their tokens
            # would cost never reaches a cost limit; say that it was not in force.
            # Read once more: a short trial can end between two readings.
            spent, basis = _spend(runtime)
            manifest["execution"]["cost_limit_enforced"] = cost_seen or bool(spent)
            manifest["execution"]["cost_limit_basis"] = basis

        # The coordinator must join all children before returning. Do not grade
        # while background workers can still mutate the shared result package.
        def descendants(a):
            r = runtime.record_for(a)
            for child in r.children:
                yield runtime.record_for(child)
                yield from descendants(child)

        children = list(descendants(addr))
        if status == "completed" and any(r.status not in {"idle", "terminated"} for r in children):
            status = "failed"
            error = "Coordinator returned before descendants finished successfully"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if runtime is not None:
                runtime.shutdown()
            for log in logs:
                log.close()
        except Exception as exc:
            status = "failed"
            error = f"Shutdown failed: {exc}"
        try:
            stray = reap(run / "workspace")
            if stray:
                manifest["execution"]["reaped_pids"] = stray
        except Exception as exc:
            status = "failed"
            error = f"Could not stop leftover processes: {exc}"
        if runtime is not None:
            manifest["execution"]["observed_root"] = (
                dict(runtime.record_for(addr).meta) if "addr" in locals() else None)
            if hasattr(runtime, "costs_by_agent"):
                try:
                    manifest["execution"]["cost_usd"] = runtime.total_cost()
                    manifest["execution"]["costs_by_agent"] = {
                        a.id: c for a, c in runtime.costs_by_agent()}
                except Exception as exc:
                    manifest["execution"]["cost_error"] = f"{type(exc).__name__}: {exc}"
        # Tool outputs too long for the context sit in each sandbox; move them
        # out, so the graded workspace holds the agents' work alone.
        try:
            from toolbench.external_record import relocate_tool_output
            moved = relocate_tool_output(run, flavor)
            if moved:
                manifest["execution"]["tool_output_moved"] = moved
        except Exception as exc:
            status = "failed"
            error = f"Could not move tool output out of the workspace: {exc}"
        manifest["execution"].update(status=status, ended_at=now(), error=error,
                                     native_traces=flavor.native, status_source=flavor.adapter)
        write(run / "external-run.json", manifest)
        # Which source each served toolkit came from. A linked checkout has no
        # version of its own, so its revision and content are what identify it.
        try:
            from toolbench.toolkit_identity import served_toolkits
            manifest["execution"]["toolkits"] = served_toolkits(run, flavor, toolkits_before)
            write(run / "external-run.json", manifest)
        except Exception as exc:
            manifest["execution"]["toolkits_error"] = f"{type(exc).__name__}: {exc}"
            write(run / "external-run.json", manifest)
        # The trial record and transcript; a failure here never changes the
        # execution, and `toolbench external record` can rebuild them.
        try:
            from toolbench.external_record import write_records
            write_records(run)
        except Exception as exc:
            manifest["execution"]["records_error"] = f"{type(exc).__name__}: {exc}"
            write(run / "external-run.json", manifest)
    return manifest
