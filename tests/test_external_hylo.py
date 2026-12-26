"""The Hylo adapter: a Hylo root workflow as a trial, with Hylo's own names."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from toolbench.core.benchmark import YamlBenchmark
from toolbench.external import evaluate, prepare, read
from toolbench.external_hylo import CONJURE, HYLO, execute, flavor_of
from toolbench.external_record import relocate_tool_output, write_records
from tests.test_external import benchmark  # noqa: F401  (fixture)

CONFIG = "llms: {}\nroot:\n  engine: codex\n  role_prompt: ignored\n  tools: []\n"


def scripted(run, seen=None):
    """A builder whose root writes the answer; no provider is called."""
    from hylo import AgentSpec, Runtime

    class Engine:
        def step(self, prompt):
            if seen is not None:
                seen.update(prompt=prompt, cwd=os.getcwd())
            (run / "workspace/answer.txt").write_text("42")
            (run / "workspace/certified").touch()
            return "done"

    def builder(cfg, **kw):
        if seen is not None:
            seen.update(store=cfg.runtime.store_dir, loadout=getattr(cfg.toolbase, "loadout", None),
                        root_loadout=cfg.root.toolbase_loadout, toolkits=cfg.root.toolkits)
        rt = Runtime(store_dir=Path(cfg.runtime.store_dir), session_id=kw["session_id"], engine_factory=lambda record, runtime: Engine(),
                     spawn_listener=kw["spawn_listener"])
        return rt, rt.root(AgentSpec(role_prompt=cfg.root.role_prompt))

    return builder


def hylo_block(b, key="hylo"):
    (b / "runtime.yaml").write_text("runtime:\n  max_depth: 1\n")
    (b / "profile.yaml").write_text("name: kit-profile\ninclude: [kit]\nversions:\n  kit: 1.2.3\n")
    (b / "benchmark.yaml").write_text(
        (b / "benchmark.yaml").read_text()
        + f"{key}:\n  runtime: runtime.yaml\n  toolbase:\n    loadout: kit-profile\n    profile: profile.yaml\n")


def test_cli_lists_both_adapters():
    from click.testing import CliRunner
    from toolbench.cli import cli
    out = CliRunner().invoke(cli, ["external", "--help"]).output
    for name in ("hylo", "conjure", "review", "compare"):
        assert name in out


def test_hylo_trial_runs_and_is_graded(benchmark, tmp_path):  # noqa: F811
    pytest.importorskip("hylo")
    run = tmp_path / "run"
    prepare(benchmark, run)
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    seen = {}
    manifest = execute(run, config, timeout=5, builder=scripted(run, seen))
    e = manifest["execution"]
    assert e["status"] == "completed" and e["engine"] == "hylo" and e["status_source"] == "hylo_adapter"
    assert e["hylo_version"] and e["native_traces"] == "hylo-native"
    assert "Write answer.txt" in seen["prompt"]
    assert Path(seen["store"]) == run.resolve() / "hylo-native"
    assert (run / "hylo-config.json").is_file() and not (run / "conjure-native").exists()
    assert flavor_of(run) is HYLO
    assert evaluate(run)["accepted"]
    trial = read(run / "trial.json")
    assert trial["schema_version"] == "hylo-trial-1.0" and trial["harness"]["id"] == "hylo"
    assert trial["harness"]["hylo_version"] == e["hylo_version"]
    assert trial["benchmark"]["task_sha256"] == manifest["task_sha256"]
    with pytest.raises(ValueError, match="already started"):
        execute(run, config, builder=scripted(run))


def test_actual_hylo_builder(benchmark, tmp_path, monkeypatch):  # noqa: F811
    """Config -> build_runtime -> engine dispatch -> completion, with only the
    model-facing engine replaced."""
    pytest.importorskip("hylo")
    import hylo.runner
    run = tmp_path / "run"
    prepare(benchmark, run)
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)

    class Engine:
        def step(self, prompt):
            (run / "workspace/answer.txt").write_text("42")
            (run / "workspace/certified").touch()
            return "done"

    monkeypatch.setattr(hylo.runner, "_build_codex_engine", lambda **kwargs: Engine())
    result = execute(run, config, timeout=10)
    assert result["execution"]["status"] == "completed", result["execution"]
    assert read(run / "hylo-config.json")["runtime"]["auto_approve"] is True
    # Hylo's own session manifest sits beside the journal.
    session = next((run / "hylo-native/sessions").iterdir())
    assert (session / "manifest.json").is_file()
    assert evaluate(run)["accepted"]


@pytest.mark.parametrize("key", ["hylo", "conjure"])
def test_benchmark_block_under_either_name(benchmark, tmp_path, key):  # noqa: F811
    """A benchmark written before the rename runs unchanged under Hylo."""
    pytest.importorskip("hylo")
    hylo_block(benchmark, key)
    run = tmp_path / "run"
    prepare(benchmark, run)
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG.replace("  tools: []\n", "  tools: []\n  toolkits: [broad]\n"))
    seen = {}
    manifest = execute(run, config, timeout=5, builder=scripted(run, seen))
    assert manifest["execution"]["status"] == "completed"
    applied = manifest["execution"]["benchmark_hylo"]
    assert applied["toolbase"]["loadout"] == "kit-profile" and applied["runtime_sha256"]
    assert seen["loadout"] == seen["root_loadout"] == "kit-profile" and not seen["toolkits"]
    assert Path(seen["cwd"]).resolve() == run.resolve()
    assert (run / ".toolbase/serve.yaml").read_text() == "default:\n  loadout: kit-profile\n"


def test_both_blocks_are_refused(benchmark, tmp_path):  # noqa: F811
    hylo_block(benchmark, "hylo")
    (benchmark / "benchmark.yaml").write_text(
        (benchmark / "benchmark.yaml").read_text() + "conjure:\n  deliverable: answer.txt\n")
    run = tmp_path / "run"
    prepare(benchmark, run)
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG)
    with pytest.raises(ValueError, match="both"):
        execute(run, config, timeout=5, builder=lambda *a, **k: None)


def test_block_paths_anchor_at_the_declaring_yaml(benchmark):  # noqa: F811
    hylo_block(benchmark)
    block = YamlBenchmark(benchmark).cfg["hylo"]
    assert block["runtime"] == str((benchmark / "runtime.yaml").resolve())
    assert block["toolbase"]["profile"] == str((benchmark / "profile.yaml").resolve())


def test_tool_output_leaves_the_workspace(tmp_path):
    run = tmp_path / "run"
    ws = run / "workspace"
    for d in [ws / ".hylo/tool-output", ws / "unit/.hylo/tool-output", ws / "old/.conjure/tool-output"]:
        d.mkdir(parents=True)
        (d / "out.txt").write_text("long")
    assert relocate_tool_output(run, HYLO) == [".hylo/tool-output", "unit/.hylo/tool-output"]
    assert (run / "hylo-native/tool-output/unit/.hylo/tool-output/out.txt").read_text() == "long"
    assert not (ws / ".hylo").exists() and (ws / "old/.conjure/tool-output").is_dir()
    # Without a flavor, what either generation left is moved to its own place.
    assert relocate_tool_output(run) == ["old/.conjure/tool-output"]
    assert (run / "conjure-native/tool-output/old/.conjure/tool-output/out.txt").is_file()


def test_a_conjure_run_is_still_read(tmp_path, benchmark):  # noqa: F811
    """Records of a run made with the earlier package are rebuilt under its names."""
    from tests.test_external_record import session
    run = tmp_path / "run"
    prepare(benchmark, run)
    manifest = read(run / "external-run.json")
    manifest["execution"].update(status="completed", engine="conjure", started_at=100.0, ended_at=110.0,
                                 conjure_version="0.2.9")
    (run / "external-run.json").write_text(json.dumps(manifest))
    session(run)
    assert flavor_of(run) is CONJURE
    trial = write_records(run)
    assert trial["schema_version"] == "conjure-trial-1.0"
    assert trial["harness"] == trial["harness"] | {"id": "conjure", "conjure_version": "0.2.9"}


def test_linked_toolkit_source_is_recorded(tmp_path, monkeypatch):
    """A linked checkout is identified by revision, cleanliness and content."""
    from toolbench import toolkit_identity as ti
    source = tmp_path / "kit"
    source.mkdir()
    (source / "tool.py").write_text("x = 1\n")
    (source / ".gitignore").write_text("*.log\n")
    git = lambda *a: subprocess.run(  # noqa: E731
        ["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", *a], check=True, capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "first")
    slots = tmp_path / "slots"
    (slots / "kit/editable-dev").mkdir(parents=True)
    (slots / "kit/editable-dev/.tb_meta.json").write_text(json.dumps(
        {"editable": True, "source_path": str(source), "env_from": "1.0.0"}))
    (slots / "kit/1.0.0").mkdir()
    (slots / "kit/1.0.0/.tb_meta.json").write_text(json.dumps({"editable": False}))
    monkeypatch.setattr(ti, "_slot", lambda name, version: slots / name / version)

    clean = ti.toolkit_identity("kit", "editable-dev")
    assert clean["linked"] and clean["environment_from"] == "1.0.0"
    assert len(clean["source"]["revision"]) == 40 and clean["source"]["dirty"] is False
    # An ignored file is not part of the source; an edit is.
    (source / "run.log").write_text("noise")
    assert ti.toolkit_identity("kit", "editable-dev")["source"] == clean["source"]
    (source / "tool.py").write_text("x = 2\n")
    edited = ti.toolkit_identity("kit", "editable-dev")["source"]
    assert edited["dirty"] is True and edited["revision"] == clean["source"]["revision"]
    assert edited["content_sha256"] != clean["source"]["content_sha256"]

    released = ti.toolkit_identity("kit", "1.0.0")
    assert released == {"version": "1.0.0", "linked": False}
    assert ti.toolkit_identity("kit", "9.9.9")["error"] == "toolkit slot not found"

    # A source that changed between the start and the end of a trial is flagged.
    run = tmp_path / "run"
    (run / ".toolbase/loadouts").mkdir(parents=True)
    (run / ".toolbase/loadouts/p.yaml").write_text("versions:\n  kit: editable-dev\n")
    before = ti.identities(ti.pinned_versions(run))
    assert ti.served_toolkits(run, HYLO, before)["kit"]["changed_during_run"] is False
    (source / "tool.py").write_text("x = 3\n")
    after = ti.served_toolkits(run, HYLO, before)["kit"]
    assert after["changed_during_run"] is True
    assert after["source_before"]["content_sha256"] == edited["content_sha256"]
