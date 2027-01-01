"""Evals: a task judged by a written review, and runs of it compared."""
import json

import pytest
from click.testing import CliRunner

from toolbench import compare, review
from toolbench.cli import cli
from toolbench.core.benchmark import YamlBenchmark
from toolbench.core.eval_spec import DEFAULT_AXES, EvalSpec
from toolbench.external import evaluate, prepare, read, task_digest, write

EVAL = """name: eval-test
version: '1'
kind: eval
default_variant: standard
expectations:
  quantities:
    - id: width
      description: Width of the state
      unit: GeV
      context: {value: 4.0e-3, source: "a paper, Table 2"}
    - id: lifetime
      description: Lifetime of the state
"""


def make_eval(tmp_path, text=EVAL, name="eval"):
    b = tmp_path / name
    v = b / "variants/standard"
    v.mkdir(parents=True)
    (b / "benchmark.yaml").write_text(text)
    (v / "variant.yaml").write_text("name: standard\nuser_prompt_file: user.md\nsystem_prompt_file: system.md\n")
    (v / "user.md").write_text("Compute the width and the lifetime.")
    (v / "system.md").write_text("Test role")
    return b


@pytest.fixture
def eval_dir(tmp_path):
    return make_eval(tmp_path)


def finished(run, *, status="completed", toolkits=None, tools=None, started=100.0):
    """Mark a prepared run as executed, with the records an adapter leaves."""
    manifest = read(run / "external-run.json")
    manifest["execution"].update(status=status, engine="hylo", started_at=started, ended_at=started + 60,
                                 models={"root": "model-a"}, toolkits=toolkits or {})
    write(run / "external-run.json", manifest)
    write(run / "trial.json", {"agents": [{"id": "ag-root", "label": "root"}],
                               "totals": {"agents": 1, "n_tool_calls": sum((tools or {}).values()),
                                          "n_tool_errors": 0, "tool_calls_by_name": tools or {},
                                          "cost_usd": 1.5}})
    return manifest


def document(**over):
    doc = {
        "reviewer": {"name": "reviewer-1", "kind": "agent"},
        "axes": {a["id"]: {"verdict": "pass", "justification": "seen in the transcript"} for a in DEFAULT_AXES},
        "quantities": {"width": {"value": 8.0e-3, "unit": "GeV", "where": "results/width.json"},
                       "lifetime": {"reported": False, "note": "the run stopped before it"}},
        "gaps": [{"step": "unit conversion", "done_instead": "by hand", "severity": "minor"}],
        "defects": [],
        "summary": "Width from a tool; lifetime missing.",
    }
    doc.update(over)
    return doc


# ------------------------------------------------------------------ the kind


def test_eval_needs_no_rubric(eval_dir):
    b = YamlBenchmark(eval_dir)
    assert b.kind == "eval" and not b.graded
    assert [q.id for q in b.eval_spec.quantities] == ["width", "lifetime"]
    assert [a.id for a in b.eval_spec.axes] == [a["id"] for a in DEFAULT_AXES]


def test_a_benchmark_still_needs_its_rubric(tmp_path):
    b = make_eval(tmp_path, EVAL.replace("kind: eval\n", "").split("expectations:")[0])
    with pytest.raises(ValueError, match="no stages"):
        YamlBenchmark(b)


@pytest.mark.parametrize("text,match", [
    (EVAL.replace("kind: eval", "kind: exam"), "unknown kind"),
    (EVAL.replace("kind: eval\n", "") + "rubric:\n  type: stagewise\n  stages:\n    - {id: s, weight: 1, checks: []}\n",
     "belongs to an eval"),
    (EVAL + "    - id: width\n", "appears twice"),
    (EVAL.replace('source: "a paper, Table 2"', 'note: "from memory"'), "needs its source"),
    (EVAL.replace("value: 4.0e-3", "value: big"), "finite number"),
    (EVAL + "review:\n  axes: []\n", "review.axes is empty"),
    (EVAL + "review:\n  axes:\n    - {id: only}\n", "needs a 'question'"),
    (EVAL + "    - id: x\n      answer: 3\n", "unknown keys"),
])
def test_malformed_eval_is_refused_at_load(tmp_path, text, match):
    with pytest.raises(ValueError, match=match):
        YamlBenchmark(make_eval(tmp_path, text))


def test_own_axes_replace_the_defaults(tmp_path):
    b = YamlBenchmark(make_eval(tmp_path, EVAL + "review:\n  axes:\n    - {id: only, question: 'Is it right?'}\n"))
    assert [a.to_dict() for a in b.eval_spec.axes] == [{"id": "only", "question": "Is it right?"}]


def test_run_refuses_an_eval_without_rubric(eval_dir, capsys):
    from toolbench.cli import main
    assert main(["run", "--benchmark", str(eval_dir), "--max-cost-usd", "1"]) == 2
    assert "toolbench external" in capsys.readouterr().err


def test_expectations_never_reach_the_workspace(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    for p in run.rglob("*"):
        if p.is_file() and p.name != "external-run.json":
            assert "4.0e-3" not in p.read_text() and "Table 2" not in p.read_text()
    assert "Table 2" not in json.dumps(read(run / "external-run.json"))


def test_evaluate_without_rubric_gives_no_grade(eval_dir, tmp_path):
    run = tmp_path / "run"
    manifest = prepare(eval_dir, run)
    assert manifest["kind"] == "eval" and manifest["graded"] is False
    result = evaluate(run, "completed")
    assert result["grade"] is None and result["accepted"] is None and result["graded"] is False
    out = CliRunner().invoke(cli, ["external", "evaluate", str(run)])
    assert out.exit_code == 0 and "judged by a review" in out.output


def test_an_eval_with_a_rubric_is_graded_too(tmp_path):
    b = make_eval(tmp_path, EVAL + "checks: checks.py\nrubric:\n  type: stagewise\n  stages:\n"
                                   "    - {id: answer, weight: 1, checks: [{answer: {}}]}\n")
    (b / "checks.py").write_text("def answer(root, params):\n    return (root / 'a').exists(), 'a'\n"
                                 "CHECKS = {'answer': answer}\n")
    assert YamlBenchmark(b).graded
    run = tmp_path / "run"
    prepare(b, run)
    (run / "workspace/a").touch()
    assert evaluate(run, "completed")["accepted"] is True


def test_task_digest_names_the_task_not_its_location(tmp_path):
    a = prepare(make_eval(tmp_path, name="one"), tmp_path / "r1")
    b = prepare(make_eval(tmp_path, name="two"), tmp_path / "r2")
    assert a["task_sha256"] == b["task_sha256"] == task_digest(a)
    c = prepare(make_eval(tmp_path, EVAL.replace("4.0e-3", "5.0e-3"), name="three"), tmp_path / "r3")
    assert c["task_sha256"] != a["task_sha256"]


# ------------------------------------------------------------------ review


def test_template_lays_out_the_eval(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run, tools={"WidthTool": 2})
    t = review.template(run)
    assert set(t["review"]["axes"]) == {a["id"] for a in DEFAULT_AXES}
    assert set(t["review"]["quantities"]) == {"width", "lifetime"}
    assert t["guide"]["quantities"][0]["context"]["value"] == 4.0e-3
    assert t["run"]["tool_calls_by_name"] == {"WidthTool": 2} and t["run"]["execution_status"] == "completed"


def test_review_is_stored_and_kept(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    before = finished(run)
    first = review.submit(run, document())
    width = first["quantities"]["width"]
    assert width["ratio"] == pytest.approx(2.0) and width["within_factor_ten"] is True
    assert first["quantities"]["lifetime"] == first["quantities"]["lifetime"] | {"reported": False}
    assert first["axes"]["tools_used"]["question"] == DEFAULT_AXES[0]["question"]
    second = review.submit(run, document(summary="Second reading."))
    assert [r["review_id"] for r in review.reviews(run)] == [first["review_id"], second["review_id"]]
    assert review.latest(run)["summary"] == "Second reading."
    # The execution record and the evaluation are untouched by a review.
    assert read(run / "external-run.json") == before


@pytest.mark.parametrize("change,match", [
    ({"axes": {"tools_used": {"verdict": "pass", "justification": "x"}}}, "'workflow' is not answered"),
    ({"axes": {a["id"]: {"verdict": "good", "justification": "x"} for a in DEFAULT_AXES}}, "verdict must be one of"),
    ({"axes": {a["id"]: {"verdict": "pass", "justification": " "} for a in DEFAULT_AXES}}, "needs its justification"),
    ({"quantities": {"width": {"value": 1.0, "where": "f"}}}, "'lifetime' is not addressed"),
    ({"quantities": {"width": {"value": "about 4"}, "lifetime": {"reported": False, "note": "n"}}}, "finite number"),
    ({"quantities": {"width": {"value": 1.0}, "lifetime": {"reported": False, "note": "n"}}}, "which file or call"),
    ({"quantities": {"width": {"reported": False}, "lifetime": {"reported": False, "note": "n"}}}, "why it is not reported"),
    ({"gaps": [{"step": "s", "done_instead": "d", "severity": "huge"}]}, "severity must be one of"),
    ({"defects": [{"tool": "T", "severity": "major"}]}, "`description` is required"),
    ({"reviewer": {"name": "root"}}, "is an agent of this run"),
    ({"reviewer": {}}, "reviewer.name"),
    ({"summary": ""}, "`summary` is required"),
    ({"score": 0.9}, "unknown keys"),
    ({"withheld_result_used": {"used": True}}, "which result and where"),
])
def test_review_is_checked_against_the_eval(eval_dir, tmp_path, change, match):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    with pytest.raises(review.ReviewError, match=match):
        review.submit(run, document(**change))
    assert not (run / "reviews").exists()


def test_every_problem_is_reported_at_once(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    with pytest.raises(review.ReviewError) as caught:
        review.submit(run, {"axes": {}, "quantities": {}})
    assert len(caught.value.problems) >= 7


def test_ratio_is_context_never_a_score(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    far = review.submit(run, document(quantities={
        "width": {"value": 4.0e-6, "unit": "GeV", "where": "f"}, "lifetime": {"value": 1.0, "where": "f"}}))
    assert far["quantities"]["width"]["within_factor_ten"] is False
    assert far["quantities"]["width"]["log10_ratio"] == pytest.approx(-3.0)
    assert far["quantities"]["lifetime"]["context"] is None and "ratio" not in far["quantities"]["lifetime"]
    assert "score" not in far
    other_unit = review.submit(run, document(quantities={
        "width": {"value": 4.0, "unit": "MeV", "where": "f"}, "lifetime": {"reported": False, "note": "n"}}))
    assert "not compared" in other_unit["quantities"]["width"]["comparison"]
    assert "ratio" not in other_unit["quantities"]["width"]


@pytest.mark.parametrize("unit", ["1", "dimensionless", " ", None])
def test_a_pure_number_is_compared_however_its_unit_is_written(tmp_path, unit):
    run = tmp_path / "run"
    prepare(make_eval(tmp_path, EVAL.replace("    - id: lifetime", "    - id: coupling\n      description: A coupling\n"
                                             "      context: {value: 0.5, source: s}\n    - id: lifetime")), run)
    finished(run)
    stored = review.submit(run, document(quantities={
        "width": {"reported": False, "note": "n"}, "lifetime": {"reported": False, "note": "n"},
        "coupling": {"value": 0.25, "unit": unit, "where": "f"}}))
    assert stored["quantities"]["coupling"]["ratio"] == 0.5


def test_only_a_finished_untouched_run_is_reviewed(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    with pytest.raises(ValueError, match="not finished"):
        review.submit(run, document())
    finished(run)
    (run / ".execution-lock").mkdir()
    with pytest.raises(ValueError, match="still locked"):
        review.submit(run, document())
    (run / ".execution-lock").rmdir()
    (eval_dir / "benchmark.yaml").write_text(EVAL.replace("4.0e-3", "9.0e-3"))
    with pytest.raises(ValueError, match="drift"):
        review.submit(run, document())


def test_a_benchmark_can_be_reviewed_on_the_default_axes(tmp_path):
    from tests.test_external import benchmark as fixture
    b = fixture.__wrapped__(tmp_path)
    run = tmp_path / "run"
    prepare(b, run)
    finished(run)
    record = review.submit(run, document(quantities={}))
    assert record["kind"] == "benchmark" and set(record["axes"]) == {a["id"] for a in DEFAULT_AXES}


def test_review_cli(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    runner = CliRunner()
    shown = runner.invoke(cli, ["external", "review", str(run), "--template"])
    assert shown.exit_code == 0
    filled = json.loads(shown.output)
    filled["review"] = document()
    path = tmp_path / "review.json"
    path.write_text(json.dumps(filled))            # the filled template, whole
    done = runner.invoke(cli, ["external", "review", str(run), "--file", str(path)])
    assert done.exit_code == 0 and json.loads(done.output)["axes"]["workflow"] == "pass"
    path.write_text(json.dumps(document(summary="")))
    bad = runner.invoke(cli, ["external", "review", str(run), "--file", str(path)])
    assert bad.exit_code != 0 and "`summary` is required" in bad.output
    assert runner.invoke(cli, ["external", "review", str(run)]).exit_code != 0


# ------------------------------------------------------------------ compare


def linked(revision, content, version="editable-dev", dirty=False):
    return {"kit": {"version": version, "linked": True,
                    "source": {"revision": revision, "dirty": dirty, "content_sha256": content}}}


def test_iterations_of_one_eval_are_compared(eval_dir, tmp_path):
    runs = []
    for i, (kit, tools, doc) in enumerate([
        (linked("a" * 40, "c1"), {"Shell": 4},
         document(axes={a["id"]: {"verdict": "fail", "justification": "by hand"} for a in DEFAULT_AXES},
                  gaps=[{"step": "width", "done_instead": "by hand", "severity": "blocking"}])),
        (linked("b" * 40, "c2"), {"Shell": 1, "WidthTool": 2},
         document(quantities={"width": {"value": 4.4e-3, "unit": "GeV", "where": "f"},
                              "lifetime": {"value": 1.5e-22, "where": "f"}}, gaps=[])),
    ]):
        run = tmp_path / "runs" / f"iteration-{i + 1}"
        run.parent.mkdir(exist_ok=True)
        prepare(eval_dir, run)
        finished(run, toolkits=kit, tools=tools, started=100.0 + 1000 * i)
        review.submit(run, doc)
        runs.append(run)
    assert [p.name for p in compare.runs_under(tmp_path / "runs")] == ["iteration-1", "iteration-2"]
    result = compare.compare(compare.runs_under(tmp_path / "runs"))
    assert result["comparable"] and len(result["rows"]) == 2
    change = result["changes"][0]
    assert change["toolkits"] == [{"toolkit": "kit", "change": "moved", "fields": ["revision", "content_sha256"],
                                   "from": {"version": "editable-dev", "revision": "a" * 40},
                                   "to": {"version": "editable-dev", "revision": "b" * 40}}]
    assert {v["axis"]: v["direction"] for v in change["verdicts"]} == {a["id"]: "better" for a in DEFAULT_AXES}
    assert change["tools_first_used"] == ["WidthTool"] and change["tools_no_longer_used"] == []
    assert {"quantity": "lifetime", "change": "now reported"} in change["quantities"]
    moved = next(q for q in change["quantities"] if q["quantity"] == "width")
    assert moved["factor"] == pytest.approx(0.55)
    assert change["gaps"] == {"blocking": -1}
    text = compare.render(result)
    assert "kit editable-dev @aaaaaaaa" in text and "tools first used: WidthTool" in text
    assert "tools_used: fail -> pass (better)" in text and "NOT COMPARABLE" not in text
    out = CliRunner().invoke(cli, ["external", "compare", "--under", str(tmp_path / "runs")])
    assert out.exit_code == 0 and "[1] -> [2]" in out.output
    as_json = CliRunner().invoke(cli, ["external", "compare", *map(str, runs), "--json"])
    assert json.loads(as_json.output)["task_sha256"] == result["task_sha256"]


def test_runs_of_different_tasks_are_not_compared(tmp_path):
    one = tmp_path / "r1"
    two = tmp_path / "r2"
    prepare(make_eval(tmp_path, name="a"), one)
    prepare(make_eval(tmp_path, EVAL.replace("4.0e-3", "5.0e-3"), name="b"), two)
    with pytest.raises(ValueError, match="not trials of one task"):
        compare.compare([one, two])
    result = compare.compare([one, two], allow_drift=True)
    assert result["comparable"] is False and result["task_sha256"] is None
    assert compare.render(result).startswith("NOT COMPARABLE")
    out = CliRunner().invoke(cli, ["external", "compare", str(one), str(two)])
    assert out.exit_code != 0 and "--allow-drift" in out.output


def test_unreviewed_and_unfinished_runs_have_a_row(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    r = compare.row(run)
    assert r["review"] is None and r["grade"] is None and r["execution"]["status"] == "prepared"
    assert "review     none" in compare.render(compare.compare([run]))


def test_a_source_edited_in_place_shows_as_a_content_change(eval_dir, tmp_path):
    rows = []
    for i, content in enumerate(["c1", "c2"]):
        run = tmp_path / f"r{i}"
        prepare(eval_dir, run)
        finished(run, toolkits=linked("a" * 40, content, dirty=bool(i)), started=100.0 + i)
        rows.append(run)
    result = compare.compare(rows)
    assert result["changes"][0]["toolkits"][0]["fields"] == ["content_sha256"]
    text = compare.render(result)
    assert "(content changed)" in text and "@aaaaaaaa+" in text


def test_spec_round_trip():
    spec = EvalSpec.from_blocks({"quantities": [{"id": "q", "context": {"value": 1.0, "source": "s"}}]}, None)
    assert spec.to_dict()["quantities"][0]["context"] == {"value": 1.0, "source": "s"}
    assert spec.quantity("q").id == "q" and spec.quantity("z") is None


# ------------------------------------------------------------------ edge cases


def test_null_entries_do_not_pass_for_answers(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    with pytest.raises(review.ReviewError) as caught:
        review.submit(run, document(axes={a["id"]: None for a in DEFAULT_AXES},
                                    quantities={"width": None, "lifetime": None}))
    text = str(caught.value)
    assert text.count("is not answered") == 3 and text.count("is not addressed") == 2


@pytest.mark.parametrize("entry,match", [
    ({"reported": False, "value": 3.0, "note": "n"}, "keep one"),
    ({"value": 1.0, "unit": 5, "where": "f"}, "`unit` must be text"),
])
def test_contradictory_quantity_entries_are_refused(eval_dir, tmp_path, entry, match):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    with pytest.raises(review.ReviewError, match=match):
        review.submit(run, document(quantities={"width": entry, "lifetime": {"reported": False, "note": "n"}}))


def test_reviewer_name_is_matched_whatever_its_case(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    with pytest.raises(review.ReviewError, match="is an agent of this run"):
        review.submit(run, document(reviewer={"name": "Root"}))


def test_a_template_filled_for_another_run_is_refused(eval_dir, tmp_path):
    one, two = tmp_path / "r1", tmp_path / "r2"
    for run in (one, two):
        prepare(eval_dir, run)
        finished(run)
    filled = review.template(one)
    filled["review"] = document()
    with pytest.raises(ValueError, match="written for run"):
        review.submit(two, filled)
    assert review.submit(one, filled)["run_id"] == read(one / "external-run.json")["run_id"]


def test_json_numbers_without_a_dot_are_numbers(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    path = tmp_path / "review.json"
    path.write_text(json.dumps(document(quantities={
        "width": {"value": 1e-05, "unit": "GeV", "where": "f"}, "lifetime": {"reported": False, "note": "n"}})))
    assert "1e-05" in path.read_text()
    out = CliRunner().invoke(cli, ["external", "review", str(run), "--file", str(path)])
    assert out.exit_code == 0, out.output
    b = YamlBenchmark(make_eval(tmp_path, EVAL.replace("4.0e-3", "4e-3"), name="nodot"))
    assert b.eval_spec.quantity("width").context["value"] == pytest.approx(4e-3)


def test_ungraded_evaluate_exit_code_follows_the_execution(eval_dir, tmp_path):
    for status, code in (("completed", 0), ("failed", 1)):
        run = tmp_path / status
        prepare(eval_dir, run)
        # `main` is the entry point; it turns a command's return value into the exit code.
        from toolbench.cli import main
        assert main(["external", "evaluate", str(run), "--execution-status", status]) == code


def test_files_named_by_path_are_part_of_the_task(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "rt.yaml").write_text("runtime:\n  max_depth: 1\n")
    b = make_eval(tmp_path, EVAL + "hylo:\n  runtime: ../shared/rt.yaml\n")
    first = prepare(b, tmp_path / "r1")
    assert first["references"]["hylo.runtime"]
    (shared / "rt.yaml").write_text("runtime:\n  max_depth: 2\n")
    with pytest.raises(ValueError, match="names by path"):
        evaluate(tmp_path / "r1", "completed")
    assert prepare(b, tmp_path / "r2")["task_sha256"] != first["task_sha256"]


def test_os_droppings_do_not_change_the_task(eval_dir, tmp_path):
    first = prepare(eval_dir, tmp_path / "r1")
    (eval_dir / ".DS_Store").write_bytes(b"\0")
    (eval_dir / "variants/.DS_Store").write_bytes(b"\0")
    assert prepare(eval_dir, tmp_path / "r2")["task_sha256"] == first["task_sha256"]
    assert evaluate(tmp_path / "r1", "completed")["graded"] is False     # and no drift


def test_runs_prepared_before_these_records_still_work(eval_dir, tmp_path):
    run = tmp_path / "run"
    prepare(eval_dir, run)
    manifest = finished(run)
    for key in ("task_sha256", "kind", "graded", "references"):
        manifest.pop(key)
    write(run / "external-run.json", manifest)
    assert review.submit(run, document())["task_sha256"] is None
    assert compare.row(run)["task_sha256"] and compare.render(compare.compare([run]))
    assert evaluate(run)["grade"] is None


def test_quantity_origins_require_successful_calls(eval_dir, tmp_path):
    import gzip
    run = tmp_path / "run"
    prepare(eval_dir, run)
    finished(run)
    assert review.submit(run, document())["quantities"]["width"]["origin"] == "unknown"
    with gzip.open(run / "transcript.jsonl.gz", "wt") as out:
        for cid, name, text in [("a", "kit__F", "0.008"), ("b", "shell", "0.008"),
                                ("c", "kit__F", '{"status":"refused"}')]:
            print(json.dumps(dict(type="tool_call", name=name, call_id=cid, ok=True, result=text)), file=out)
    for origin, ids in [("tool", ["a"]), ("mixed", ["a"]), ("manual", []), ("script", [])]:
        doc = document()
        doc["quantities"]["width"].update(origin=origin, call_ids=ids)
        stored = review.submit(run, doc)["quantities"]["width"]
        assert (stored["origin"], stored["call_ids"]) == (origin, ids)
    for origin, ids in [("tool", []), ("mixed", ["b"]), ("tool", ["c"]), ("tool", ["missing"]),
                        ("manual", ["a"]), ("other", [])]:
        doc = document()
        doc["quantities"]["width"].update(origin=origin, call_ids=ids)
        with pytest.raises(review.ReviewError):
            review.submit(run, doc)
