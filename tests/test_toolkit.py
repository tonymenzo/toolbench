"""The toolkit: Toolbench's evals as tools an agent calls."""
import json
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytest.importorskip("hylo")
pytest.importorskip("orchestral")

TOOLKIT = Path(__file__).resolve().parent.parent / "toolkit"

QUANTITIES = [{"id": "area", "description": "Area of the triangle", "context": {"value": 6, "source": "half base times height"}},
              {"id": "perimeter", "description": "Perimeter of the triangle"}]

# A trial process with a scripted engine in place of a model: `mode` chooses what the root does.
DRIVER = textwrap.dedent('''
    import sys, time
    from pathlib import Path
    from hylo import AgentSpec, Runtime
    from toolbench.external_hylo import execute
    run, config, timeout, mode = Path(sys.argv[1]), sys.argv[2], float(sys.argv[3]), sys.argv[4]
    profile = sys.argv[5] if len(sys.argv) > 5 else None

    class Engine:
        def step(self, prompt):
            if mode == "slow":
                time.sleep(600)
            (run / "workspace/results.json").write_text('{"area": 6, "perimeter": 12}')
            return "The area is 6 and the perimeter is 12."

    def builder(cfg, **kw):
        rt = Runtime(store_dir=Path(cfg.runtime.store_dir), session_id=kw["session_id"],
                     engine_factory=lambda record, runtime: Engine(), spawn_listener=kw["spawn_listener"])
        return rt, rt.root(AgentSpec(role_prompt=cfg.root.role_prompt, label="root"))

    if mode == "dies":
        sys.exit("the configuration could not be read")      # before anything is recorded
    execute(run, config, timeout=timeout, builder=builder, profile=profile)
''')


def _result(text: str) -> dict:
    """A tool's JSON, under its ``Error: `` line when the call failed."""
    failed = text.startswith("Error: ")
    data = json.loads(text[text.index("\n{") + 1:] if failed else text)
    assert failed == (data.get("status") == "error"), text[:200]     # a failure reads as one, and only a failure
    return data


@pytest.fixture

def kit(tmp_path, monkeypatch):
    """The toolkit's tools bound to a working directory, with scripted trials."""
    monkeypatch.syspath_prepend(str(TOOLKIT))
    for name in [m for m in sys.modules if m == "tools" or m.startswith("tools.")]:
        monkeypatch.delitem(sys.modules, name)
    import tools
    from tools.evals import trials
    base = tmp_path / "work"
    base.mkdir()
    (base / "trial.yaml").write_text("llms: {}\nroot:\n  engine: codex\n  role_prompt: The system's own prompt\n  tools: []\n")
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    mode = {"value": "answer"}
    monkeypatch.setattr(trials, "launch_command", lambda run, config, timeout_s, toolkits, max_cost_usd:
                        [sys.executable, str(driver), str(run), str(config), str(timeout_s), mode["value"]]
                        + ([str(toolkits)] if toolkits else []))

    def call(tool, /, **args):
        return _result(getattr(tools, tool)(base_directory=str(base), **args)._run())

    call.base, call.mode = base, mode
    yield call
    # Never leave a scripted trial behind.
    for driver_file in base.rglob("driver.json"):
        pid = json.loads(driver_file.read_text()).get("pid")
        try:
            import os, signal
            os.kill(pid, signal.SIGKILL)
        except (OSError, TypeError):
            pass


def define(kit, **over):
    args = dict(eval_dir="evals/triangle", name="triangle", quantities=QUANTITIES,
                task="A right triangle has legs 3 and 4. Give its area and perimeter in results.json.")
    args.update(over)
    return kit("DefineEval", **args)


def review_document(**over):
    doc = {"reviewer": {"name": "reviewer", "kind": "agent"},
           "axes": {a: {"verdict": "partly", "justification": "no tool call returned the numbers"}
                    for a in ("tools_used", "order_of_magnitude", "workflow")},
           "quantities": {"area": {"value": 6, "where": "workspace/results.json"},
                          "perimeter": {"value": 12, "where": "workspace/results.json"}},
           "gaps": [{"step": "area", "done_instead": "by hand", "proposed_tool": "TriangleArea", "severity": "major"}],
           "defects": [], "withheld_result_used": {"used": False}, "summary": "Right numbers, by hand."}
    doc.update(over)
    return doc


def test_manifest_lists_exactly_the_exported_tools(kit):
    import yaml
    import tools
    manifest = yaml.safe_load((TOOLKIT / "toolkit.yaml").read_text())
    declared = {t["name"]: t for t in manifest["tools"]}
    assert set(declared) == set(tools.__all__)
    for name, entry in declared.items():
        module = __import__(entry["module"], fromlist=[name])
        assert getattr(module, name) is getattr(tools, name)
        bundles = entry["bundle"] if isinstance(entry["bundle"], list) else [entry["bundle"]]
        assert set(bundles) <= set(manifest["bundles"])
    # The roles stay apart: nothing in `run` or `read` shows expectations or records a judgement.
    def held(name):
        b = declared[name]["bundle"]
        return set(b if isinstance(b, list) else [b])
    for name in ("ReviewTemplate", "SubmitReview", "GradeTrial"):
        assert held(name) == {"judge"}
    assert held("DefineEval") == {"define"}
    # A comparison shows each quantity's ratio to its context value, which gives the context away.
    assert held("CompareTrials") == {"define", "judge"}
    for name in ("StartTrial", "TrialStatus", "StopTrial", "ListTrials", "ReadTrial"):
        assert held(name) <= {"run", "read"}


def test_define_and_check(kit):
    made = define(kit)
    assert made["status"] == "ok" and made["kind"] == "eval" and made["graded"] is False
    assert [q["id"] for q in made["quantities"]] == ["area", "perimeter"] and len(made["axes"]) == 3
    assert made["system_prompt"] is None
    assert kit("CheckEval", eval_dir="evals/triangle")["task"].startswith("A right triangle")
    # A second definition does not silently replace the first.
    assert "already holds an eval" in define(kit)["error"]
    # A changed eval is a new one, in a new place.
    changed = define(kit, eval_dir="evals/triangle-2", version="2", task="Another task.", system_prompt="Be brief.")
    assert changed["version"] == "2" and changed["system_prompt"].strip() == "Be brief."


def test_a_failed_definition_leaves_nothing(kit):
    """Seed paths that cannot both exist fail after the first files are written."""
    (kit.base / "f.txt").write_text("x")
    failed = define(kit, seed_files={"a": "f.txt", "a/b": "f.txt"})
    assert failed["status"] == "error"
    assert not (kit.base / "evals/triangle").exists()
    assert [p.name for p in (kit.base / "evals").iterdir()] == [] if (kit.base / "evals").exists() else True
    assert define(kit)["status"] == "ok"


@pytest.mark.parametrize("over,match", [
    ({"eval_dir": "../outside"}, "outside the working directory"),
    ({"name": "bad name"}, "letters, digits"),
    ({"task": " "}, "task is required"),
    ({"quantities": []}, "at least one expected quantity"),
    ({"quantities": [{"id": "a", "context": {"value": 1}}]}, "needs its source"),
    ({"axes": [{"id": "x"}]}, "needs a 'question'"),
    ({"seed_files": {"../x": "trial.yaml"}}, "inside the workspace"),
    ({"seed_files": {"x": "missing.txt"}}, "does not exist"),
])
def test_define_refusals_write_nothing(kit, over, match):
    result = define(kit, **over)
    assert result["status"] == "error" and match in result["error"]
    assert not (kit.base / "evals").exists()


def test_seed_files_reach_the_trial_and_expectations_do_not(kit):
    (kit.base / "data.csv").write_text("3,4\n")
    define(kit, seed_files={"inputs/data.csv": "data.csv"})
    started = kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/t1", config="trial.yaml", timeout_s=30)
    assert started["status"] == "ok", started
    done = kit("TrialStatus", run="trials/triangle/t1", wait_s=30)
    assert done["phase"] == "completed", done
    workspace = kit.base / "trials/triangle/t1/workspace"
    assert (workspace / "inputs/data.csv").read_text() == "3,4\n"
    for path in workspace.rglob("*"):
        if path.is_file():
            assert "half base times height" not in path.read_text()


def test_a_trial_from_start_to_comparison(kit):
    define(kit)
    profiles = {}
    for label, version in (("dev-1", "0.1.0-dev.1"), ("dev-2", "0.1.0-dev.2")):
        profiles[label] = f"candidate-{label}.yaml"
        (kit.base / profiles[label]).write_text(f"versions:\n  kit: {version}\ntoolkits:\n  kit: {{}}\n")
    assert "timeout_s" in kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/x",
                             config="trial.yaml", timeout_s=0)["error"]
    assert not (kit.base / "trials").exists()

    started = kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/dev-1", config="trial.yaml",
                  timeout_s=30, toolkits=profiles["dev-1"])
    assert started["status"] == "ok" and started["phase"] == "starting" and started["limits"]["timeout_s"] == 30
    assert "already exists" in kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/dev-1",
                                   config="trial.yaml", timeout_s=30)["error"]
    done = kit("TrialStatus", run="trials/triangle/dev-1", wait_s=30, log_tail_lines=5)
    assert done["phase"] == "completed" and done["records"]["trial.json"], done
    assert done["process_alive"] is False

    run = kit.base / "trials/triangle/dev-1"
    native = json.loads((run / "trial.json").read_text())["artifacts"]["native"]
    stack = run / ".toolbase/traces" / Path(native).name
    stack.mkdir(parents=True, exist_ok=True)
    (stack / "calls.jsonl").write_text('{"id":"c-example"}')
    summary = kit("ReadTrial", run="trials/triangle/dev-1", section="summary")
    assert summary["tooltrace"]["stack"] == stack.relative_to(kit.base).as_posix()
    assert summary["tooltrace"]["calls"] == (stack / "calls.jsonl").relative_to(kit.base).as_posix()
    assert summary["tooltrace"]["native"] == "trials/triangle/dev-1/" + native
    assert summary["role_prompt"]["source"] == "config"         # the system kept its own prompt
    assert summary["toolkits"]["kit"]["version"] == "0.1.0-dev.1"
    assert summary["agents"][0]["label"] == "root"
    talk = kit("ReadTrial", run="trials/triangle/dev-1", section="conversation")
    assert any("legs 3 and 4" in row.get("text", "") for row in talk["conversation"])
    files = kit("ReadTrial", run="trials/triangle/dev-1", section="files")
    assert {"path": "results.json", "bytes": 28} in files["files"]
    assert kit("ReadTrial", run="trials/triangle/dev-1", section="tool_calls")["total"] == 0
    assert "section must be one of" in kit("ReadTrial", run="trials/triangle/dev-1", section="everything")["error"]
    assert "call_id" in kit("ReadTrial", run="trials/triangle/dev-1", section="call")["error"]

    template = kit("ReviewTemplate", run="trials/triangle/dev-1")
    assert template["run"]["tooltrace"] == summary["tooltrace"]
    assert template["guide"]["quantities"][0]["context"]["value"] == 6
    assert template["run"]["directory"] == "trials/triangle/dev-1"
    refused = kit("SubmitReview", run="trials/triangle/dev-1", review=review_document(reviewer={"name": "root"}))
    assert refused["status"] == "error" and any("agent of this run" in p for p in refused["problems"])
    filled = dict(template, review=review_document())
    stored = kit("SubmitReview", run="trials/triangle/dev-1", review=filled)
    assert stored["status"] == "ok" and stored["quantities"]["area"]["ratio"] == 1.0 and stored["gaps"] == 1
    assert kit("GradeTrial", run="trials/triangle/dev-1") == kit("GradeTrial", run="trials/triangle/dev-1") | {
        "graded": False, "accepted": None, "score": None}

    kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/dev-2", config="trial.yaml",
        timeout_s=30, toolkits=profiles["dev-2"])
    assert kit("TrialStatus", run="trials/triangle/dev-2", wait_s=30)["phase"] == "completed"
    kit("SubmitReview", run="trials/triangle/dev-2", review=review_document(
        axes={a: {"verdict": "pass", "justification": "seen"} for a in ("tools_used", "order_of_magnitude", "workflow")},
        gaps=[]))

    listed = kit("ListTrials", under="trials/triangle")
    assert [(t["run"], t["phase"], t["reviewed"]) for t in listed["trials"]] == [
        ("trials/triangle/dev-1", "completed", True), ("trials/triangle/dev-2", "completed", True)]
    compared = kit("CompareTrials", under="trials/triangle")
    assert compared["comparable"] and compared["unreviewed"] == []
    change = compared["changes"][0]
    assert change["toolkits"][0]["from"]["version"] == "0.1.0-dev.1" and change["toolkits"][0]["to"]["version"] == "0.1.0-dev.2"
    assert {v["direction"] for v in change["verdicts"]} == {"better"} and change["gaps"] == {"major": -1}
    assert "kit 0.1.0-dev.1" in compared["text"]
    assert "give runs, or under" in kit("CompareTrials")["error"]

    # A file written into a trial's workspace after it ended is named: it is not the trial's work.
    assert "workspace_changed_after_trial" not in summary
    workspace = kit.base / "trials/triangle/dev-1/workspace"
    (workspace / "copied.json").write_text("{}")
    (workspace / "results.json").write_text("{}")
    kit("GradeTrial", run="trials/triangle/dev-1")              # a later evaluation does not make it the trial's
    after = kit("ReadTrial", run="trials/triangle/dev-1", section="summary")
    assert after["workspace_changed_after_trial"] == {"added": ["copied.json"], "changed": ["results.json"]}


def test_one_trial_at_a_time_and_stop(kit):
    define(kit)
    kit.mode["value"] = "slow"
    assert kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/a", config="trial.yaml", timeout_s=900)["status"] == "ok"
    deadline = time.time() + 30
    while kit("TrialStatus", run="trials/triangle/a")["phase"] != "running" and time.time() < deadline:
        time.sleep(0.2)
    running = kit("TrialStatus", run="trials/triangle/a")
    assert running["phase"] == "running" and running["process_alive"] and "activity" in running
    busy = kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/b", config="trial.yaml", timeout_s=900)
    assert "still running" in busy["error"] and not (kit.base / "trials/triangle/b").exists()
    assert "still locked" in kit("SubmitReview", run="trials/triangle/a", review=review_document())["error"]
    assert "still running" in kit("GradeTrial", run="trials/triangle/a")["error"]
    assert "reason is required" in kit("StopTrial", run="trials/triangle/a", reason="")["error"]

    stopped = kit("StopTrial", run="trials/triangle/a", reason="taking too long", grace_s=3)
    assert stopped["status"] == "ok" and stopped["phase"] == "failed" and stopped["process_alive"] is False
    assert stopped["stopped"] in ("interrupted", "killed") and stopped["locked"] is False
    assert "taking too long" in ((stopped["error"] or "") + (stopped["stop_reason"] or ""))
    assert not (kit.base / "trials/triangle/a/.execution-lock").exists()
    assert "not running" in kit("StopTrial", run="trials/triangle/a", reason="again")["error"]
    # A stopped trial can still be read, and the next one can start.
    assert kit("ReadTrial", run="trials/triangle/a", section="summary")["status"] == "ok"
    kit.mode["value"] = "answer"
    assert kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/b", config="trial.yaml", timeout_s=30)["status"] == "ok"
    assert kit("TrialStatus", run="trials/triangle/b", wait_s=30)["phase"] == "completed"


def test_paths_stay_inside_the_working_directory(kit, tmp_path):
    define(kit)
    outside = tmp_path / "elsewhere"
    for name, args in [
        ("CheckEval", {"eval_dir": str(outside)}),
        ("StartTrial", {"eval_dir": "evals/triangle", "run": "../escape", "config": "trial.yaml", "timeout_s": 5}),
        ("StartTrial", {"eval_dir": "evals/triangle", "run": "trials/t", "config": "/etc/hosts", "timeout_s": 5}),
        ("ListTrials", {"under": ".."}),
        ("ReadTrial", {"run": "../x", "section": "summary"}),
    ]:
        result = kit(name, **args)
        assert result["status"] == "error" and "outside the working directory" in result["error"], (name, result)
    assert "not a trial" in kit("TrialStatus", run="evals/triangle")["error"]
    inside_eval = kit("StartTrial", eval_dir="evals/triangle", run="evals/triangle/run", config="trial.yaml", timeout_s=5)
    assert inside_eval["status"] == "error" and "outside benchmark sources" in inside_eval["error"]


def _record(kit, run, **execution):
    path = kit.base / run / "external-run.json"
    data = json.loads(path.read_text())
    data["execution"].update(execution)
    path.write_text(json.dumps(data))


def test_stop_never_signals_a_process_that_is_not_the_trial(kit):
    """Once a trial's process is gone, the system can give its pid to another."""
    import subprocess, sys
    define(kit)
    kit.mode["value"] = "dies"                         # the trial's process ends without closing its record
    assert kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/a", config="trial.yaml", timeout_s=60)["status"] == "ok"
    time.sleep(1.5)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        driver = kit.base / "trials/triangle/a/driver.json"
        data = json.loads(driver.read_text())
        data["pid"] = other.pid                        # the old start time stays
        data["started"] = "Thu Jan  1 00:00:00 1970"
        driver.write_text(json.dumps(data))
        _record(kit, "trials/triangle/a", status="running")
        status = kit("TrialStatus", run="trials/triangle/a")
        assert status["phase"] == "abandoned" and status["process_alive"] is False and status["error"]
        stopped = kit("StopTrial", run="trials/triangle/a", reason="gone", grace_s=1)
        assert stopped["stopped"] == "already gone" and stopped["phase"] == "failed"
        assert other.poll() is None
    finally:
        other.kill(); other.wait()


def test_a_lock_left_by_a_dead_process_is_cleared(kit):
    define(kit)
    kit.mode["value"] = "dies"
    assert kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/a", config="trial.yaml", timeout_s=60)["status"] == "ok"
    time.sleep(1.5)
    run = kit.base / "trials/triangle/a"
    _record(kit, "trials/triangle/a", status="failed", error="killed late")   # final status written, lock not released
    (run / ".execution-lock").mkdir(exist_ok=True)
    assert kit("TrialStatus", run="trials/triangle/a")["locked"] is True
    stopped = kit("StopTrial", run="trials/triangle/a", reason="clear the lock")
    assert stopped["status"] == "ok" and stopped["locked"] is False and stopped["phase"] == "failed"


def test_the_command_line_carries_the_limits(tmp_path):
    """The fixture replaces the command; this is the one a real trial is started with."""
    sys.path.insert(0, str(TOOLKIT))
    try:
        source = (TOOLKIT / "tools/evals/trials.py").read_text()
    finally:
        sys.path.remove(str(TOOLKIT))
    scope = {}
    start = source.index("def launch_command")
    exec("import sys\nfrom pathlib import Path\n" + source[start:source.index("\n\n\n", start)], scope)
    command = scope["launch_command"](tmp_path / "run", tmp_path / "c.yaml", 120.0, tmp_path / "l.yaml", 2.5)
    from click.testing import CliRunner
    from toolbench.cli import cli
    shown = CliRunner().invoke(cli, command[3:] + ["--help"])
    assert shown.exit_code == 0, shown.output
    for option in ("--config", "--timeout", "--toolbase-profile", "--max-cost-usd"):
        assert option in command and option in shown.output


def test_source_warnings_name_uncommitted_and_changed_source(kit):
    define(kit)
    assert kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/a", config="trial.yaml", timeout_s=30)["status"] == "ok"
    assert kit("TrialStatus", run="trials/triangle/a", wait_s=20)["source_warnings"] == []
    _record(kit, "trials/triangle/a", toolkits={
        "a": {"linked": True, "source": {"dirty": True}, "changed_during_run": False},
        "b": {"linked": True, "source": {"dirty": False}, "changed_during_run": True},
        "c": {"linked": False, "version": "1.0.0"}})
    warnings = kit("TrialStatus", run="trials/triangle/a")["source_warnings"]
    assert len(warnings) == 2 and "uncommitted" in warnings[0] and "changed while" in warnings[1]


def test_operator_files_reach_every_trial_workspace(kit, tmp_path):
    import tools
    files = tmp_path / "operator"
    (files / ".agent").mkdir(parents=True)
    (files / ".agent/settings.json").write_text("{}")
    define(kit)
    out = _result(tools.StartTrial(base_directory=str(kit.base), trial_workspace_files=str(files),
                                      eval_dir="evals/triangle", run="trials/triangle/a", config="trial.yaml",
                                      timeout_s=30)._run())
    assert out["status"] == "ok", out
    assert (kit.base / "trials/triangle/a/workspace/.agent/settings.json").is_file()
    done = kit("TrialStatus", run="trials/triangle/a", wait_s=20)
    assert done["phase"] == "completed", done
    missing = _result(tools.StartTrial(base_directory=str(kit.base), trial_workspace_files=str(tmp_path / "none"),
                                          eval_dir="evals/triangle", run="trials/triangle/b", config="trial.yaml",
                                          timeout_s=30)._run())
    assert "not a directory" in missing["error"] and not (kit.base / "trials/triangle/b").exists()


def test_the_sessions_default_loadout_is_what_a_trial_is_served(kit, tmp_path):
    import tools
    default = tmp_path / "operator-loadout.yaml"                 # outside the working directory
    default.write_text("versions:\n  kit: 2.0.0\ntoolkits:\n  kit: {}\n")
    define(kit)
    started = _result(tools.StartTrial(base_directory=str(kit.base), trial_toolkits=str(default),
                                          eval_dir="evals/triangle", run="trials/triangle/a", config="trial.yaml",
                                          timeout_s=30)._run())
    assert started["status"] == "ok", started
    assert kit("TrialStatus", run="trials/triangle/a", wait_s=20)["phase"] == "completed"
    served = (kit.base / "trials/triangle/a/.toolbase/loadouts/operator-loadout.yaml").read_text()
    assert "kit: 2.0.0" in served
    gone = _result(tools.StartTrial(base_directory=str(kit.base), trial_toolkits=str(tmp_path / "none.yaml"),
                                       eval_dir="evals/triangle", run="trials/triangle/b", config="trial.yaml",
                                       timeout_s=30)._run())
    assert "trial_toolkits" in gone["error"]


def test_a_live_trial_is_live_whatever_the_asking_environment(kit, monkeypatch):
    """The start time is read in one fixed locale and zone, and "cannot tell" is not "dead"."""
    from tools.evals import trials
    define(kit)
    kit.mode["value"] = "slow"
    assert kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/a", config="trial.yaml", timeout_s=600)["status"] == "ok"
    time.sleep(1.0)
    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    monkeypatch.setenv("LC_ALL", "fr_FR.UTF-8")
    time.tzset()
    assert kit("TrialStatus", run="trials/triangle/a")["process_alive"] is True
    monkeypatch.setattr(trials, "_started", lambda pid: trials.UNKNOWN)       # ps missing, or timing out
    assert kit("TrialStatus", run="trials/triangle/a")["phase"] in ("starting", "running")
    refused = kit("StartTrial", eval_dir="evals/triangle", run="trials/triangle/b", config="trial.yaml", timeout_s=600)
    assert "still running" in refused["error"]
    monkeypatch.undo()
    time.tzset()


def test_operator_files_that_cannot_be_placed_leave_no_run(kit, tmp_path):
    import tools
    (kit.base / "input.txt").write_text("3 4 5\n")
    made = kit("DefineEval", eval_dir="evals/seeded", name="seeded", task="Read data/input.txt.",
               quantities=QUANTITIES, seed_files={"data/input.txt": "input.txt"})
    assert made["status"] == "ok", made

    def start(files, run):
        return _result(tools.StartTrial(base_directory=str(kit.base), trial_workspace_files=str(files),
                                           eval_dir="evals/seeded", run=run, config="trial.yaml", timeout_s=30)._run())

    clash = tmp_path / "clash"
    (clash / "data").mkdir(parents=True)
    (clash / "data" / "input.txt").write_text("9 9 9\n")
    out = start(clash, "trials/seeded/a")
    assert "cannot replace a seed file" in out["error"] and not (kit.base / "trials/seeded/a").exists()
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "gone").symlink_to(tmp_path / "nowhere")
    out = start(broken, "trials/seeded/a")
    assert "could not be copied" in out["error"] and not (kit.base / "trials/seeded/a").exists()
    assert start(tmp_path / "missing", "trials/seeded/a")["error"] and not (kit.base / "trials/seeded/a").exists()


def test_an_eval_is_readable_as_its_neighbours_and_a_failure_leaves_no_directories(kit):
    import os
    define(kit)
    umask = os.umask(0)
    os.umask(umask)
    assert (kit.base / "evals/triangle").stat().st_mode & 0o777 == 0o777 & ~umask
    (kit.base / "f.txt").write_text("x")
    out = define(kit, eval_dir="deep/a/b", seed_files={"a": "f.txt", "a/b": "f.txt"})   # fails while writing
    assert out["status"] == "error" and not (kit.base / "deep").exists()


def test_trial_trace_is_scoped_to_the_recorded_session(tmp_path):
    from toolbench.review import trial_trace

    trial = {"artifacts": {"native": "hylo-native/sessions/one"}}
    traces = tmp_path / ".toolbase/traces"
    other = traces / "two"
    other.mkdir(parents=True)
    (other / "calls.jsonl").write_text("{}")
    assert not any(trial_trace(tmp_path, trial).values())
    assert not any(trial_trace(tmp_path, {}).values())
    assert not any(trial_trace(tmp_path, {"artifacts": {"native": "../sessions/two"}}).values())
    one = traces / "one"
    one.symlink_to(other)
    assert not any(trial_trace(tmp_path, trial).values())
    one.unlink()
    one.mkdir()
    (one / "calls.jsonl").symlink_to(other / "calls.jsonl")
    (one / "commands.jsonl").touch()
    assert not any(trial_trace(tmp_path, trial).values())
    (one / "commands.jsonl").write_text("{}")
    paths = trial_trace(tmp_path, trial)
    assert paths["calls"] is None and paths["commands"] == str(one / "commands.jsonl")
