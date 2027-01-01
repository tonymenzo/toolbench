"""A written review of a finished run: the judgement of an eval.

A rubric grades artifacts with checks. A review is what a reader of the run
concludes: for each axis of the eval a verdict and its justification, the
value found for each expected quantity, the steps no tool covered, and the
tool defects met. It is the record an eval is compared by across runs
(``toolbench.compare``).

A review is submitted as a document::

    {
      "reviewer": {"name": "r1", "kind": "agent"},          # kind: agent | person
      "axes": {
        "tools_used": {"verdict": "partly", "justification": "..."},
        ...one entry per axis of the eval...
      },
      "quantities": {
        "width": {"value": 4.3e-3, "unit": "GeV", "where": "results/width.json"},
        "lifetime": {"reported": false, "note": "the run stopped before it"}
      },
      "gaps": [
        {"step": "...", "done_instead": "...", "proposed_tool": "...", "severity": "major"}
      ],
      "defects": [
        {"tool": "...", "description": "...", "call_id": "...", "severity": "blocking"}
      ],
      "withheld_result_used": {"used": false, "note": ""},
      "summary": "..."
    }

``template`` returns that document with the eval's axes and quantities laid
out and the run's facts beside them, for the reviewer to fill. ``submit``
checks it against the eval, computes each quantity's ratio to its context
value, and stores it: ``reviews/<id>.json`` (every review is kept) and
``external-review.json`` (the latest).

A review never changes a run's execution record or its rule grade, and a
ratio is never turned into a score.
"""
from __future__ import annotations

import gzip
import json
import math
import uuid
from pathlib import Path

from toolbench.core.eval_spec import DEFAULT_AXES, Axis, EvalSpec

SCHEMA_VERSION = "review-1.0"
ORIGINS = ("tool", "script", "manual", "mixed", "unknown")
VERDICTS = ("pass", "partly", "fail")
SEVERITIES = ("blocking", "major", "minor")
REVIEWER_KINDS = ("agent", "person")
FINISHED = ("completed", "failed", "timed_out")
LATEST = "external-review.json"


class ReviewError(ValueError):
    """A review document that does not fit its eval. ``problems`` lists every fault."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("Review rejected:\n" + "\n".join(f"- {p}" for p in self.problems))


def _load(run_dir):
    """The run, its manifest and the benchmark it was prepared from, drift refused."""
    from toolbench.external import read, verify
    run = Path(run_dir).resolve()
    manifest = read(run / "external-run.json")
    benchmark, _ = verify(run, manifest)
    return run, manifest, benchmark


def _spec(benchmark) -> EvalSpec:
    """The eval's axes and quantities; a benchmark is reviewed on the default axes."""
    return benchmark.eval_spec or EvalSpec(axes=tuple(Axis(**a) for a in DEFAULT_AXES))


def trial_trace(run: Path, trial: dict) -> dict:
    """Point only to the recorded session of this trial. Never guess from siblings."""
    paths = dict(stack=None, calls=None, commands=None, agents=None, messages=None, native=None)
    native = (trial.get("artifacts") or {}).get("native")
    if not isinstance(native, str):
        return paths
    parts = Path(native).parts
    if (len(parts) != 3 or parts[0] not in {"hylo-native", "conjure-native"}
            or parts[1] != "sessions" or parts[2] == ".."):
        return paths

    def directory(*components):
        path = run
        for name in components:
            path = path / name
            if path.is_symlink() or not path.is_dir():
                return None
        return path

    session = directory(*parts)
    if session:
        paths["native"] = str(session)
    stack = directory(".toolbase", "traces", parts[2])
    if stack:
        for key in ("calls", "commands", "agents", "messages"):
            path = stack / f"{key}.jsonl"
            if not path.is_symlink() and path.is_file() and path.stat().st_size:
                paths[key] = str(path)
                paths["stack"] = str(stack)
    return paths


def _trial_facts(run: Path, manifest: dict) -> dict:
    """What the records say about the run, to orient a reviewer. Read-only."""
    from toolbench.external import read
    execution = manifest.get("execution") or {}
    facts = {"execution_status": execution.get("status"), "error": execution.get("error"),
             "engine": execution.get("engine"), "toolkits": execution.get("toolkits")}
    trial_file = run / "trial.json"
    if trial_file.is_file():
        trial = read(trial_file)
        totals = trial.get("totals") or {}
        facts.update(
            tooltrace=trial_trace(run, trial),
            wall_clock_s=(trial.get("execution") or {}).get("wall_clock_s"),
            agents=[{"label": a.get("label"), "engine": a.get("engine"), "model": a.get("model"),
                     "n_tool_calls": a.get("n_tool_calls")} for a in trial.get("agents") or []],
            n_tool_calls=totals.get("n_tool_calls"), n_tool_errors=totals.get("n_tool_errors"), tool_outcomes=totals.get("tool_outcomes"),
            tool_calls_by_name=totals.get("tool_calls_by_name"),
            cost_usd=totals.get("cost_usd"), transcript=(trial.get("artifacts") or {}).get("transcript"))
    result_file = run / "external-result.json"
    if result_file.is_file():
        result = read(result_file)
        facts["rule_grade"] = ({"score": result["grade"]["score"], "accepted": result.get("accepted")}
                               if result.get("grade") else None)
    return facts


def template(run_dir) -> dict:
    """The review document for this run, empty, with the eval's questions and
    expectations and the run's facts beside it."""
    run, manifest, benchmark = _load(run_dir)
    spec = _spec(benchmark)
    return {
        "review": {
            "reviewer": {"name": "", "kind": "agent"},
            "axes": {a.id: {"verdict": "", "justification": ""} for a in spec.axes},
            "quantities": {q.id: {"value": None, "unit": q.unit, "where": "", "origin": "unknown", "call_ids": []} for q in spec.quantities},
            "gaps": [],
            "defects": [],
            "withheld_result_used": {"used": None, "note": ""},
            "summary": "",
        },
        "guide": {
            "origins": list(ORIGINS), "verdicts": list(VERDICTS), "severities": list(SEVERITIES),
            "axes": [a.to_dict() for a in spec.axes],
            "quantities": [q.to_dict() for q in spec.quantities],
            "gap": {"step": "what the task needed", "done_instead": "what the run did",
                    "proposed_tool": "optional: the tool that would have covered it",
                    "severity": "how much it weakened the answer"},
            "defect": {"tool": "the tool", "description": "what it did wrong",
                       "call_id": "optional: the call in the transcript", "severity": "as for a gap"},
            "not_reported": 'for a quantity the run does not give: {"reported": false, "note": "why"}',
        },
        "run": {"run_id": manifest["run_id"], "task_sha256": manifest.get("task_sha256"),
                "benchmark": {k: manifest["benchmark"][k] for k in ("name", "version")},
                "kind": benchmark.kind, "variant": manifest["variant"], "directory": str(run),
                "workspace": str(run / "workspace"), **_trial_facts(run, manifest)},
    }


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_axes(doc, spec: EvalSpec, problems: list[str]) -> dict:
    axes = doc.get("axes")
    if not isinstance(axes, dict):
        problems.append("`axes` must be a mapping from axis id to {verdict, justification}")
        return {}
    wanted = [a.id for a in spec.axes]
    for missing in [a for a in wanted if axes.get(a) is None]:
        problems.append(f"axis {missing!r} is not answered")
    for extra in [a for a in axes if a not in wanted]:
        problems.append(f"axis {extra!r} is not an axis of this eval (axes: {wanted})")
    out = {}
    for axis in spec.axes:
        entry = axes.get(axis.id)
        if entry is None:
            continue
        if not isinstance(entry, dict):
            problems.append(f"axis {axis.id!r} must be a mapping")
            continue
        verdict, why = entry.get("verdict"), _text(entry.get("justification"))
        if verdict not in VERDICTS:
            problems.append(f"axis {axis.id!r}: verdict must be one of {list(VERDICTS)} (got {verdict!r})")
        if not why:
            problems.append(f"axis {axis.id!r}: a verdict needs its justification")
        out[axis.id] = {"question": axis.question, "verdict": verdict, "justification": why}
    return out


def _check_calls(run: Path, quantities: dict, problems: list[str]) -> None:
    """Resolve production references. Reviewers still check the value and units."""
    wanted = {cid for item in quantities.values() for cid in item.get("call_ids", [])}
    if not wanted:
        return
    from toolbench.external_record import call_outcome
    seen = set()
    usable = set()
    try:
        with gzip.open(run / "transcript.jsonl.gz", "rt", encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if row.get("type") != "tool_call" or row.get("call_id") not in wanted:
                    continue
                cid = row["call_id"]
                if cid in seen:
                    problems.append(f"ambiguous call_id {cid!r}")
                seen.add(cid)
                name = row.get("name") or ""
                text = row.get("result") or ""
                if (row.get("ok") is True and name and name.lower().split("__")[-1] not in ("shell", "bash", "exec_command")
                        and text and row.get("outcome", "returned") == "returned"
                        and call_outcome(name, text, False) == "returned"):
                    usable.add(cid)
    except (OSError, EOFError, ValueError) as exc:
        problems.append(f"cannot verify tool origins against transcript: {exc}")
        return
    for cid in sorted(wanted - usable):
        problems.append(f"no successful production tool call for {cid!r}")


def _check_quantities(doc, spec: EvalSpec, problems: list[str]) -> dict:
    given = doc.get("quantities") or {}
    if not isinstance(given, dict):
        problems.append("`quantities` must be a mapping from quantity id to its entry")
        return {}
    wanted = [q.id for q in spec.quantities]
    for missing in [q for q in wanted if given.get(q) is None]:
        problems.append(f"quantity {missing!r} is not addressed: give its value, "
                        'or {"reported": false, "note": ...}')
    for extra in [q for q in given if q not in wanted]:
        problems.append(f"quantity {extra!r} is not expected by this eval (quantities: {wanted})")
    out = {}
    for quantity in spec.quantities:
        entry = given.get(quantity.id)
        if entry is None:
            continue
        if not isinstance(entry, dict):
            problems.append(f"quantity {quantity.id!r} must be a mapping")
            continue
        record = {"description": quantity.description, "expected_unit": quantity.unit}
        if entry.get("reported") is False:
            if entry.get("value") is not None:
                problems.append(f"quantity {quantity.id!r}: it has a value and is marked not reported; keep one")
            if not _text(entry.get("note")):
                problems.append(f"quantity {quantity.id!r}: say in `note` why it is not reported")
            record.update(reported=False, note=_text(entry.get("note")))
            out[quantity.id] = record
            continue
        value = entry.get("value")
        if not _number(value):
            problems.append(f"quantity {quantity.id!r}: `value` must be a finite number "
                            '(or mark it {"reported": false, "note": ...})')
            continue
        if not _text(entry.get("where")):
            problems.append(f"quantity {quantity.id!r}: say in `where` which file or call of the run gives it")
        unit = entry.get("unit", quantity.unit)
        if unit is not None and not isinstance(unit, str):
            problems.append(f"quantity {quantity.id!r}: `unit` must be text")
            unit = None
        origin = entry.get("origin", "unknown")
        ids = entry.get("call_ids", [])
        if origin not in ORIGINS:
            problems.append(f"quantity {quantity.id!r}: origin must be one of {ORIGINS}")
        if not isinstance(ids, list) or not all(isinstance(i, str) and i.strip() for i in ids):
            problems.append(f"quantity {quantity.id!r}: call_ids must be a list of call IDs")
            ids = []
        if (origin in ("tool", "mixed")) != bool(ids):
            problems.append(f"quantity {quantity.id!r}: supply call_ids only and always for tool or mixed origins")
        record.update(reported=True, origin=origin, call_ids=ids,
                      value=value, unit=unit, where=_text(entry.get("where")),
                      note=_text(entry.get("note")))
        record.update(_against_context(quantity, value, unit))
        out[quantity.id] = record
    return out


def _unit(unit):
    """A unit as compared: a pure number is written in several ways."""
    text = (unit or "").strip()
    return None if text.lower() in ("", "1", "dimensionless", "none") else text


def _against_context(quantity, value, unit) -> dict:
    """The ratio of a reported value to the eval's context value, when both
    are numbers in the same unit. Context only: nothing is graded on it."""
    context = quantity.context or {}
    if "value" not in context:
        return {"context": None}
    out = {"context": dict(context)}
    if _unit(quantity.unit) != _unit(unit):
        out["comparison"] = (f"not compared: reported in {unit!r}, "
                             f"context in {quantity.unit!r}")
        return out
    reference = context["value"]
    if reference == 0 or value == 0 or (value > 0) != (reference > 0):
        out["comparison"] = "not compared as a ratio: a value is zero or the signs differ"
        return out
    ratio = value / reference
    out.update(ratio=ratio, log10_ratio=math.log10(ratio), within_factor_ten=abs(math.log10(ratio)) <= 1.0)
    return out


def _check_items(doc, key: str, required: tuple[str, ...], optional: tuple[str, ...],
                 problems: list[str]) -> list[dict]:
    items = doc.get(key) or []
    if not isinstance(items, list):
        problems.append(f"`{key}` must be a list")
        return []
    out = []
    for i, item in enumerate(items):
        where = f"{key}[{i}]"
        if not isinstance(item, dict):
            problems.append(f"{where} must be a mapping")
            continue
        unknown = set(item) - set(required) - set(optional) - {"severity"}
        if unknown:
            problems.append(f"{where}: unknown keys {sorted(unknown)}")
        for name in required:
            if not _text(item.get(name)):
                problems.append(f"{where}: `{name}` is required")
        if item.get("severity") not in SEVERITIES:
            problems.append(f"{where}: severity must be one of {list(SEVERITIES)} (got {item.get('severity')!r})")
        out.append({name: _text(item.get(name)) for name in (*required, *optional) if _text(item.get(name))}
                   | {"severity": item.get("severity")})
    return out


def _check_reviewer(doc, run: Path, problems: list[str]) -> dict:
    reviewer = doc.get("reviewer")
    if not isinstance(reviewer, dict) or not _text(reviewer.get("name")):
        problems.append("`reviewer.name` is required")
        return {}
    kind = reviewer.get("kind", "agent")
    if kind not in REVIEWER_KINDS:
        problems.append(f"`reviewer.kind` must be one of {list(REVIEWER_KINDS)}")
    name = _text(reviewer.get("name"))
    # A run is not reviewed by an agent that took part in it.
    trial_file = run / "trial.json"
    if kind == "agent" and trial_file.is_file():
        from toolbench.external import read
        took_part = {str(a.get(k)).strip().casefold() for a in read(trial_file).get("agents") or []
                     for k in ("id", "label") if a.get(k)}
        if name.casefold() in took_part:
            problems.append(f"reviewer {name!r} is an agent of this run; a run is reviewed by someone else")
    out = {"name": name, "kind": kind}
    if _text(reviewer.get("note")):
        out["note"] = _text(reviewer["note"])
    return out


def validate(document: dict, spec: EvalSpec, run: Path) -> dict:
    """Check a review document against the eval; return its stored form.

    Raises :class:`ReviewError` naming every problem at once.
    """
    problems: list[str] = []
    if not isinstance(document, dict):
        raise ReviewError(["the review must be a mapping"])
    known = {"reviewer", "axes", "quantities", "gaps", "defects", "withheld_result_used", "summary"}
    unknown = set(document) - known
    if unknown:
        problems.append(f"unknown keys {sorted(unknown)}; a review has {sorted(known)}")
    reviewer = _check_reviewer(document, run, problems)
    axes = _check_axes(document, spec, problems)
    quantities = _check_quantities(document, spec, problems)
    _check_calls(run, quantities, problems)
    gaps = _check_items(document, "gaps", ("step", "done_instead"), ("proposed_tool",), problems)
    defects = _check_items(document, "defects", ("tool", "description"), ("call_id",), problems)
    withheld = document.get("withheld_result_used") or {}
    if not isinstance(withheld, dict) or withheld.get("used") not in (True, False, None):
        problems.append("`withheld_result_used.used` must be true, false or null")
        withheld = {}
    elif withheld.get("used") and not _text(withheld.get("note")):
        problems.append("`withheld_result_used`: say in `note` which result and where")
    summary = _text(document.get("summary"))
    if not summary:
        problems.append("`summary` is required")
    if problems:
        raise ReviewError(problems)
    # Records are written with sorted keys; the eval's own order is kept beside them.
    return {"reviewer": reviewer, "axes": axes, "axis_order": [a.id for a in spec.axes],
            "quantity_order": [q.id for q in spec.quantities],
            "quantities": quantities, "gaps": gaps,
            "defects": defects,
            "withheld_result_used": {"used": withheld.get("used"), "note": _text(withheld.get("note"))},
            "summary": summary}


def submit(run_dir, document: dict) -> dict:
    """Validate a review of this run and store it. Returns the stored record."""
    from toolbench.external import now, write
    run, manifest, benchmark = _load(run_dir)
    # A filled template is accepted whole: its "review" key is the document,
    # and its "run" key says which run it was written for.
    if isinstance(document, dict) and set(document) >= {"review", "run"}:
        written_for = (document.get("run") or {}).get("run_id")
        if written_for != manifest["run_id"]:
            raise ValueError(f"This review was written for run {written_for}, not {manifest['run_id']}")
        document = document["review"]
    if (run / ".execution-lock").exists():
        raise ValueError("Execution is still locked; a run is reviewed once it has ended")
    status = (manifest.get("execution") or {}).get("status")
    if status not in FINISHED:
        raise ValueError(f"Execution is not finished (status {status!r}); a run is reviewed once it has ended")
    body = validate(document, _spec(benchmark), run)
    record = {"schema_version": SCHEMA_VERSION, "review_id": str(uuid.uuid4()),
              "run_id": manifest["run_id"], "task_sha256": manifest.get("task_sha256"),
              "benchmark": {k: manifest["benchmark"][k] for k in ("name", "version")},
              "kind": benchmark.kind, "variant": manifest["variant"],
              "execution_status": status, "submitted_at": now(), **body}
    # Every review is kept; a later one does not erase an earlier one.
    folder = run / "reviews"
    folder.mkdir(exist_ok=True)
    write(folder / f"{record['review_id']}.json", record)
    write(run / LATEST, record)
    return record


def reviews(run_dir) -> list[dict]:
    """Every stored review of a run, oldest first."""
    from toolbench.external import read
    folder = Path(run_dir) / "reviews"
    found = [read(p) for p in folder.glob("*.json")] if folder.is_dir() else []
    return sorted(found, key=lambda r: r.get("submitted_at") or 0)


def latest(run_dir) -> dict | None:
    from toolbench.external import read
    path = Path(run_dir) / LATEST
    return read(path) if path.is_file() else None
