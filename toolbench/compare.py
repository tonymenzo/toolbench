"""Runs of one task side by side: what changed between them, and what came of it.

The unit is the run directory of ``toolbench external``. For each run this
module reads the records already there (``external-run.json``, ``trial.json``,
``external-result.json``, ``external-review.json``) and lays out the toolkits
it was served, what the agents called, what it cost, its rule grade and its
review. Between consecutive runs it states the differences: a toolkit that
moved to another version or revision, an axis whose verdict changed, tools
used for the first time or no longer, a quantity that moved.

Runs are comparable when they are trials of the same task, that is when their
``task_sha256`` are equal. Comparing others is refused unless asked for, and
is then marked: a change of the prompt or of the expectations is not a change
in the system under test.

No statistics are computed here. One run per version is the ordinary case;
several runs of a version are listed one by one. For paired statistics over
many trials use a benchmark with ``toolbench run``.
"""
from __future__ import annotations

from itertools import pairwise
from pathlib import Path

from toolbench.external import read, task_digest

SCHEMA_VERSION = "comparison-1.0"
_RANK = {"fail": 0, "partly": 1, "pass": 2}


def runs_under(directory) -> list[Path]:
    """The run directories directly under ``directory``, in order of start
    (runs that never started last, by name)."""
    found = [p for p in Path(directory).iterdir()
             if p.is_dir() and (p / "external-run.json").is_file()]

    def key(p: Path):
        started = (read(p / "external-run.json").get("execution") or {}).get("started_at")
        return (started is None, started or 0, p.name)

    return sorted(found, key=key)


def _optional(path: Path):
    return read(path) if path.is_file() else None


def _toolkits(execution: dict, trial: dict | None) -> dict:
    """Per served toolkit: version and, for a linked checkout, its source."""
    out = {}
    for name, identity in (execution.get("toolkits") or {}).items():
        source = identity.get("source") or {}
        out[name] = {"version": identity.get("version"), "linked": identity.get("linked"),
                     "revision": source.get("revision"), "dirty": source.get("dirty"),
                     "content_sha256": source.get("content_sha256"),
                     "changed_during_run": identity.get("changed_during_run")}
    if not out and trial:
        # A run recorded before sources were kept: the served versions alone.
        for name, version in ((trial.get("toolbase") or {}).get("served") or {}).items():
            out[name] = {"version": version, "linked": None, "revision": None, "dirty": None,
                         "content_sha256": None, "changed_during_run": None}
    return out


def _by_severity(items: list[dict]) -> dict:
    counts = {"blocking": 0, "major": 0, "minor": 0}
    for item in items or []:
        if item.get("severity") in counts:
            counts[item["severity"]] += 1
    return counts


def _review(review: dict | None) -> dict | None:
    if review is None:
        return None
    quantities = {}
    stored = review.get("quantities") or {}
    for qid in [q for q in review.get("quantity_order") or stored if q in stored]:
        q = stored[qid]
        quantities[qid] = ({"reported": False} if not q.get("reported") else
                           {"reported": True, "value": q.get("value"), "unit": q.get("unit"),
                            "ratio": q.get("ratio"), "within_factor_ten": q.get("within_factor_ten")})
    return {"review_id": review.get("review_id"), "reviewer": (review.get("reviewer") or {}).get("name"),
            "axes": {aid: (review.get("axes") or {})[aid].get("verdict")
                     for aid in review.get("axis_order") or (review.get("axes") or {})
                     if aid in (review.get("axes") or {})},
            "quantities": quantities,
            "gaps": _by_severity(review.get("gaps")), "defects": _by_severity(review.get("defects")),
            "withheld_result_used": (review.get("withheld_result_used") or {}).get("used"),
            "summary": review.get("summary")}


def row(run_dir) -> dict:
    """One run's line of the comparison, from its records."""
    run = Path(run_dir).resolve()
    manifest = read(run / "external-run.json")
    execution = manifest.get("execution") or {}
    trial = _optional(run / "trial.json")
    result = _optional(run / "external-result.json")
    totals = (trial or {}).get("totals") or {}
    grade = (result or {}).get("grade")
    started, ended = execution.get("started_at"), execution.get("ended_at")
    return {
        "run": str(run), "run_id": manifest.get("run_id"),
        # Runs prepared before the digest was stored still have most of what it is made of.
        # They lack the digests of files the benchmark names by path, so such a run compares
        # with a later one only when the benchmark names none.
        "task_sha256": manifest.get("task_sha256") or task_digest(manifest),
        "benchmark": {k: manifest["benchmark"].get(k) for k in ("name", "version")},
        "kind": manifest.get("kind", "benchmark"), "variant": manifest.get("variant"),
        "execution": {"status": execution.get("status"), "started_at": started,
                      "wall_clock_s": (ended - started) if started and ended else None,
                      "engine": execution.get("engine"), "invalid_trial": execution.get("invalid_trial")},
        "model": (execution.get("models") or {}).get("root"),
        "role_prompt": (execution.get("role_prompt") or {}).get("sha256"),
        "toolkits": _toolkits(execution, trial),
        "agents": totals.get("agents"),
        "tool_calls": totals.get("n_tool_calls"), "tool_errors": totals.get("n_tool_errors"),
        "tool_calls_by_name": totals.get("tool_calls_by_name"),
        "cost_usd": totals.get("cost_usd", execution.get("cost_usd")),
        "api_equivalent_cost_usd": totals.get("api_equivalent_cost_usd"),
        "grade": {"score": grade.get("score"), "accepted": result.get("accepted"),
                  "stages": grade.get("stages")} if grade else None,
        "review": _review(_optional(run / "external-review.json")),
    }


def _toolkit_changes(before: dict, after: dict) -> list[dict]:
    changes = []
    for name in sorted(set(before) | set(after)):
        a, b = before.get(name), after.get(name)
        if a is None or b is None:
            changes.append({"toolkit": name, "change": "added" if a is None else "removed",
                            "from": (a or {}).get("version"), "to": (b or {}).get("version")})
            continue
        moved = [k for k in ("version", "revision", "content_sha256") if a.get(k) != b.get(k)]
        if moved:
            changes.append({"toolkit": name, "change": "moved", "fields": moved,
                            "from": {k: a.get(k) for k in ("version", "revision")},
                            "to": {k: b.get(k) for k in ("version", "revision")}})
    return changes


def _verdict_changes(before: dict | None, after: dict | None) -> list[dict]:
    if not before or not after:
        return []
    out = []
    for axis in sorted(set(before["axes"]) | set(after["axes"])):
        a, b = before["axes"].get(axis), after["axes"].get(axis)
        if a == b:
            continue
        direction = None
        if a in _RANK and b in _RANK:
            direction = "better" if _RANK[b] > _RANK[a] else "worse"
        out.append({"axis": axis, "from": a, "to": b, "direction": direction})
    return out


def _quantity_changes(before: dict | None, after: dict | None) -> list[dict]:
    if not before or not after:
        return []
    out = []
    for qid in sorted(set(before["quantities"]) | set(after["quantities"])):
        a = before["quantities"].get(qid) or {}
        b = after["quantities"].get(qid) or {}
        if a.get("reported") != b.get("reported"):
            out.append({"quantity": qid, "change": "now reported" if b.get("reported") else "no longer reported"})
        elif a.get("reported") and a.get("value") != b.get("value"):
            entry = {"quantity": qid, "change": "moved", "from": a.get("value"), "to": b.get("value")}
            if a.get("value") and b.get("value") is not None:
                entry["factor"] = b["value"] / a["value"]
            out.append(entry)
    return out


def changes(before: dict, after: dict) -> dict:
    """What differs between two rows, earlier then later."""
    used_before = set(before.get("tool_calls_by_name") or {})
    used_after = set(after.get("tool_calls_by_name") or {})
    out = {
        "from": before["run_id"], "to": after["run_id"],
        "toolkits": _toolkit_changes(before["toolkits"], after["toolkits"]),
        "model": ({"from": before["model"], "to": after["model"]}
                  if before["model"] != after["model"] else None),
        # Set when the root's prompt came from the configuration and differs between the two.
        "role_prompt": bool(before.get("role_prompt") and after.get("role_prompt")
                            and before["role_prompt"] != after["role_prompt"]),
        "verdicts": _verdict_changes(before["review"], after["review"]),
        "quantities": _quantity_changes(before["review"], after["review"]),
        "tools_first_used": sorted(used_after - used_before) if after.get("tool_calls_by_name") is not None
        and before.get("tool_calls_by_name") is not None else None,
        "tools_no_longer_used": sorted(used_before - used_after) if after.get("tool_calls_by_name") is not None
        and before.get("tool_calls_by_name") is not None else None,
    }
    for key in ("gaps", "defects"):
        if before["review"] and after["review"]:
            a, b = before["review"][key], after["review"][key]
            out[key] = {s: b[s] - a[s] for s in a if b[s] != a[s]} or None
        else:
            out[key] = None
    if before["grade"] and after["grade"]:
        out["score"] = {"from": before["grade"]["score"], "to": after["grade"]["score"]}
    return out


def compare(run_dirs, *, allow_drift: bool = False) -> dict:
    """Rows for the given runs, in the order given, and the changes between
    consecutive ones. Raises ValueError when the runs are not trials of one
    task, unless ``allow_drift``."""
    rows = [row(r) for r in run_dirs]
    if not rows:
        raise ValueError("No runs to compare")
    digests = {r["task_sha256"] for r in rows}
    comparable = len(digests) == 1
    if not comparable and not allow_drift:
        listing = "\n".join(f"  {r['task_sha256'][:12]}  {r['benchmark']['name']} "
                            f"{r['benchmark']['version']} [{r['variant']}]  {r['run']}" for r in rows)
        raise ValueError("These runs are not trials of one task (benchmark files, prompts or variant "
                         "differ):\n" + listing + "\nCompare them anyway with --allow-drift (allow_drift=True); "
                         "the result is then marked as not comparable.")
    return {"schema_version": SCHEMA_VERSION, "comparable": comparable,
            "task_sha256": rows[0]["task_sha256"] if comparable else None,
            "rows": rows,
            "changes": [changes(a, b) for a, b in pairwise(rows)]}


# ------------------------------------------------------------------ text


def _short(value, n=10) -> str:
    return "-" if value is None else str(value)[:n]


def _toolkit_text(toolkits: dict) -> str:
    parts = []
    for name, t in sorted(toolkits.items()):
        tag = f"{name} {t['version']}"
        if t.get("linked"):
            tag += f" @{_short(t.get('revision'), 8)}" + ("+" if t.get("dirty") else "")
            if t.get("changed_during_run"):
                tag += " (changed during the run)"
        parts.append(tag)
    return ", ".join(parts) or "-"


def _money(value) -> str:
    return "-" if value is None else f"${value:.2f}"


def render(comparison: dict) -> str:
    """The comparison as plain text: one block per run, then the changes."""
    lines = []
    if not comparison["comparable"]:
        lines += ["NOT COMPARABLE: these runs are not trials of one task.", ""]
    axes = []
    for r in comparison["rows"]:
        for axis in (r["review"] or {}).get("axes", {}):
            if axis not in axes:
                axes.append(axis)
    for i, r in enumerate(comparison["rows"], 1):
        e = r["execution"]
        lines.append(f"[{i}] {Path(r['run']).name}   {r['benchmark']['name']} {r['benchmark']['version']} "
                     f"[{r['variant']}]   task {r['task_sha256'][:12]}")
        wall = "-" if e["wall_clock_s"] is None else f"{e['wall_clock_s'] / 60:.1f} min"
        lines.append(f"    execution  {e['status']}" + (" (invalid trial)" if e.get("invalid_trial") else "")
                     + f", {wall}, {_short(r['model'], 40)}, {_short(r['agents'])} agent(s), "
                     f"{_short(r['tool_calls'])} tool calls ({_short(r['tool_errors'])} errors), "
                     f"{_money(r['cost_usd'])}")
        lines.append(f"    toolkits   {_toolkit_text(r['toolkits'])}")
        if r["grade"]:
            lines.append(f"    grade      score {r['grade']['score']:.3f}, "
                         f"{'accepted' if r['grade']['accepted'] else 'not accepted'}")
        review = r["review"]
        if review is None:
            lines.append("    review     none")
        else:
            verdicts = ", ".join(f"{a} {review['axes'].get(a, '-')}" for a in axes)
            lines.append(f"    review     {verdicts}   (by {review['reviewer']})")
            for qid, q in review["quantities"].items():
                if not q["reported"]:
                    lines.append(f"      {qid}: not reported")
                    continue
                ratio = "" if q.get("ratio") is None else (
                    f", {q['ratio']:.3g} x context" + ("" if q["within_factor_ten"] else "  (outside a factor of ten)"))
                lines.append(f"      {qid}: {q['value']:.6g}{' ' + q['unit'] if q.get('unit') else ''}{ratio}")
            g, d = review["gaps"], review["defects"]
            lines.append(f"      gaps {g['blocking']} blocking, {g['major']} major, {g['minor']} minor; "
                         f"defects {d['blocking']} blocking, {d['major']} major, {d['minor']} minor")
            if review["withheld_result_used"]:
                lines.append("      a withheld result was used")
        lines.append("")
    for i, c in enumerate(comparison["changes"], 1):
        lines.append(f"[{i}] -> [{i + 1}]")
        said = False
        for t in c["toolkits"]:
            said = True
            if t["change"] == "moved":
                lines.append(f"    toolkit {t['toolkit']}: {t['from']['version']}"
                             f"{' @' + _short(t['from']['revision'], 8) if t['from']['revision'] else ''} -> "
                             f"{t['to']['version']}{' @' + _short(t['to']['revision'], 8) if t['to']['revision'] else ''}"
                             + ("" if set(t["fields"]) - {"content_sha256"} else " (content changed)"))
            else:
                lines.append(f"    toolkit {t['toolkit']}: {t['change']}")
        if c["model"]:
            said = True
            lines.append(f"    model: {c['model']['from']} -> {c['model']['to']}")
        if c.get("role_prompt"):
            said = True
            lines.append("    the root's system prompt changed")
        for v in c["verdicts"]:
            said = True
            lines.append(f"    {v['axis']}: {v['from']} -> {v['to']}" + (f" ({v['direction']})" if v["direction"] else ""))
        for q in c["quantities"]:
            said = True
            if q["change"] == "moved":
                factor = f" (x {q['factor']:.3g})" if "factor" in q else ""
                lines.append(f"    {q['quantity']}: {q['from']:.6g} -> {q['to']:.6g}{factor}")
            else:
                lines.append(f"    {q['quantity']}: {q['change']}")
        for key, label in (("tools_first_used", "tools first used"), ("tools_no_longer_used", "tools no longer used")):
            if c[key]:
                said = True
                lines.append(f"    {label}: {', '.join(c[key])}")
        for key in ("gaps", "defects"):
            if c[key]:
                said = True
                lines.append(f"    {key}: " + ", ".join(f"{s} {n:+d}" for s, n in c[key].items()))
        if "score" in c and c["score"]["from"] != c["score"]["to"]:
            said = True
            lines.append(f"    score: {c['score']['from']:.3f} -> {c['score']['to']:.3f}")
        if not said:
            lines.append("    no recorded difference")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
