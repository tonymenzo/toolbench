"""Eval trials in the dashboard (toolbench/dashboard/evals.py)."""

import gzip
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from toolbench.dashboard import answer, assets
from toolbench.dashboard.server import make_handler
from toolbench.dashboard.state import CampaignReader, discover_runs


def trial(root, name, *, created, status="completed", verdicts=None, pid=None, revision="a" * 40):
    d = root / "evals_of" / "portal" / name
    (d / "workspace").mkdir(parents=True)
    (d / "workspace" / "LOG.md").write_text("log")
    (d / "hylo-native" / "sessions" / "s1").mkdir(parents=True)
    (d / "hylo-native" / "sessions" / "s1" / "manifest.json").write_text("{}")   # no run of its own
    (d / "external-run.json").write_text(json.dumps(
        {"kind": "eval", "created_at": created, "benchmark": {"name": "portal", "version": "1.0"}}))
    (d / "prompts.json").write_text(json.dumps({"system": "s", "user": "u"}))
    if pid is not None:
        (d / "driver.json").write_text(json.dumps({"pid": pid}))
    if status:
        (d / "external-result.json").write_text(json.dumps({"execution_status": status}))
        (d / "trial.json").write_text(json.dumps({
            "execution": {"status": status, "wall_clock_s": 12.5},
            "totals": {"n_tool_calls": 2, "n_tool_errors": 0, "billing": "subscription",
                       "api_equivalent_cost_usd": 0.5, "tokens": {"input": 10, "output": 3},
                       "tool_calls_by_name": {"Bash": 2}},
            "trajectory": {"resolved_model": "m-1"},
            "toolbase": {"sources": {"kit": {"source": {"revision": revision, "dirty": False}}}}}))
        with gzip.open(d / "transcript.jsonl.gz", "wt") as fh:
            for row in ({"type": "tool_call", "name": "Bash", "args": {"command": "ls"}, "ok": True, "t": 2.0,
                         "result": "out", "duration_s": 0.1},
                        {"type": "assistant", "content": "done", "t": 3.0, "agent_label": "root"},
                        {"type": "turn_end", "t": 4.0}):
                fh.write(json.dumps(row) + "\n")
    if verdicts:
        (d / "external-review.json").write_text(json.dumps({
            "quantities": {"x": {"reported": True, "origin": "tool", "call_ids": ["a"], "where": "field"}},
            "summary": "fine", "reviewer": {"name": "r"}, "axis_order": list(verdicts),
            "axes": {a: {"verdict": v, "justification": "because"} for a, v in verdicts.items()},
            "gaps": [{"step": "x", "severity": "minor"}], "defects": []}))
    return d


def test_a_folder_of_eval_trials_is_one_run_in_the_order_the_trials_were_made(tmp_path):
    trial(tmp_path, "dev-1", created=20.0, verdicts={"tools": "pass", "workflow": "partly"})
    trial(tmp_path, "baseline", created=10.0, verdicts={"tools": "pass", "workflow": "pass"})
    trial(tmp_path, "dev-2", created=30.0)
    trial(tmp_path, "dev-3", created=40.0, status="timeout")
    assert discover_runs(tmp_path) == [tmp_path / "evals_of" / "portal"]   # a trial's own files hold no run

    run, = CampaignReader(tmp_path).snapshot()["runs"]
    assert (run["id"], run["kind"], run["benchmark"], run["state"]) == ("evals_of/portal", "eval", "portal", "finished")
    trials = run["cells"][0]["trials"]
    assert [(t["trial_id"], t["state"], t.get("score")) for t in trials] == [
        ("baseline", "passed", 1.0), ("dev-1", "failed", 0.75), ("dev-2", "unreviewed", None), ("dev-3", "crashed", None)]
    assert run["counts"] == {**dict.fromkeys(run["counts"], 0), "planned": 4, "passed": 1, "failed": 1,
                             "unreviewed": 1, "crashed": 1}
    assert trials[0]["revisions"] == {"kit": "aaaaaaaa"}
    assert [r["verdicts"] for r in run["reviews"]] == [
        {"tools": "pass", "workflow": "pass"}, {"tools": "pass", "workflow": "partly"}, None, None]
    assert run["subscription"] and run["api_equivalent_usd"] == 2.0


def test_a_trial_without_a_result_runs_while_its_driver_lives(tmp_path):
    trial(tmp_path, "live", created=1.0, status=None, pid=os.getpid())
    trial(tmp_path, "gone", created=2.0, status=None, pid=2 ** 22 + 12345)
    run, = CampaignReader(tmp_path).snapshot()["runs"]
    assert [t["state"] for t in run["cells"][0]["trials"]] == ["running", "interrupted"]
    assert run["state"] == "running" and run["counts"]["running"] == 1


def test_a_trial_is_inspected_as_any_other(tmp_path):
    trial(tmp_path, "baseline", created=1.0, verdicts={"tools": "pass"})
    reader = CampaignReader(tmp_path)
    detail = reader.trial_detail("evals_of/portal", "baseline")
    row = detail["row"]
    assert (row["state"], row["tool_calls"], row["resolved_model"], row["input_tokens"]) == ("passed", 2, "m-1", 10)
    assert row["review"]["axes"] == [{"name": "tools", "verdict": "pass", "question": None, "justification": "because"}]
    assert row["review"]["origins"] == [{"name": "x", "origin": "tool", "call_ids": ["a"], "where": "field"}]
    assert row["review"]["gaps"] == [{"step": "x", "severity": "minor"}]
    assert reader.trial_prompts("evals_of/portal", "baseline") == {"system": "s", "user": "u"}
    assert [e["name"] for e in reader.list_files("evals_of/portal", "baseline")["entries"]] == ["LOG.md"]
    assert reader.read_file("evals_of/portal", "baseline", "LOG.md")["text"] == "log"
    events = reader.trial_events("evals_of/portal", "baseline")
    assert [(e["type"], e.get("name") or e.get("text")) for e in events["events"]] == [("tool_call", "Bash"), ("agent", "done")]
    assert events["events"][0]["result_summary"] == "out" and events["next"] is None
    assert reader.trial_events("evals_of/portal", "baseline", since=1)["events"][0]["type"] == "agent"
    assert reader.trial_detail("evals_of/portal", "../portal") is None
    assert reader.trial_detail("evals_of/portal", "absent") is None


def test_a_host_page_gets_the_files_and_the_replies_the_page_needs(tmp_path):
    trial(tmp_path, "baseline", created=1.0, verdicts={"tools": "pass"})
    info = assets()
    assert info["global"] == "ToolbenchDashboard" and info["files"] == ["dashboard.css", "dashboard.js"]
    script = (Path(info["dir"]) / "dashboard.js").read_text()
    assert "window.ToolbenchDashboard = { mount }" in script
    assert all((Path(info["dir"]) / name).is_file() for name in info["files"])
    reader = CampaignReader(tmp_path)
    state = answer(reader, "state", {})
    assert state["poll_s"] == 3.0 and [r["id"] for r in state["runs"]] == ["evals_of/portal"]
    q = {"run": "evals_of/portal", "trial": "baseline"}
    assert answer(reader, "trial", q)["row"]["state"] == "passed"
    assert answer(reader, "events", {**q, "since": "1"})["events"][0]["type"] == "agent"
    assert answer(reader, "file", {**q, "path": "LOG.md"})["text"] == "log"
    assert answer(reader, "summary", q) is None and answer(reader, "nothing", q) is None


def test_the_own_page_answers_through_the_same_function(tmp_path):
    trial(tmp_path, "baseline", created=1.0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(CampaignReader(tmp_path), 3.0))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        get = lambda path: urllib.request.urlopen(base + path).read().decode()      # noqa: E731
        assert json.loads(get("/api/state"))["runs"][0]["kind"] == "eval"
        assert json.loads(get("/api/prompts?run=evals_of/portal&trial=baseline")) == {"system": "s", "user": "u"}
        assert 'id="toolbench-page"' in get("/") and "ToolbenchDashboard" in get("/static/dashboard.js")
        with pytest.raises(urllib.error.HTTPError):
            get("/api/nothing")
    finally:
        httpd.shutdown()
        httpd.server_close()
