"""
Eval trials in the dashboard.

A trial run through the external pipeline is a directory holding
`external-run.json`. A directory whose children are such trials is shown as
one run: its trials in the order they were made, each with the state its
review gives it. Nothing here writes.

  running      the driver that started it is alive, or its records are
               still being written
  interrupted  neither, and no result
  crashed      it ended in any way but `completed` and was not reviewed
  unreviewed   it completed and no review has been submitted
  passed       reviewed, every axis `pass`
  failed       reviewed, some axis not `pass`

A reviewed trial's score is the mean over its axes of pass = 1, partly = 0.5,
anything else = 0. It places the trial on the dashboard's scale and is no
grade: the review's verdicts and reasons are what the page lists.
"""

from __future__ import annotations

import datetime
import json
import os
import threading
import time
from pathlib import Path

from toolbench.core.run_status import STALE_AFTER_S

RUN_FILE = "external-run.json"
RESULT_FILE = "external-result.json"
REVIEW_FILE = "external-review.json"
TRIAL_FILE = "trial.json"
TRANSCRIPT = "transcript.jsonl.gz"
DRIVER_FILE = "driver.json"
DRIVER_LOG = "driver.log"
WORKSPACE = "workspace"
# A running trial's activity is rebuilt from its native session at most this often.
LIVE_REBUILD_S = 3.0
_VERDICT_SCORE = {"pass": 1.0, "partly": 0.5}


def is_trial(path: Path) -> bool:
    return (path / RUN_FILE).is_file()


def trial_dirs(run_dir: Path) -> list[Path]:
    try:
        return sorted(p for p in run_dir.iterdir() if p.is_dir() and is_trial(p))
    except OSError:
        return []


def is_run(path: Path) -> bool:
    """A directory with at least one eval trial directly beneath it."""
    return bool(trial_dirs(path))


def _json(cache, path: Path) -> dict:
    value = cache.load(path, lambda p: json.loads(p.read_text()))
    return value if isinstance(value, dict) else {}


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


def _newest(path: Path) -> float | None:
    """The latest modification under a trial's records, its workspace left out."""
    latest = None
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [d for d in dirnames if not (dirpath == str(path) and d == WORKSPACE)]
        for name in filenames:
            try:
                m = os.stat(os.path.join(dirpath, name)).st_mtime
            except OSError:
                continue
            latest = m if latest is None or m > latest else latest
    return latest


def _iso(epoch) -> str | None:
    try:
        return datetime.datetime.fromtimestamp(float(epoch), datetime.timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _revisions(trial: dict) -> dict:
    """{toolkit: short revision} of the toolkits served from a source checkout."""
    out = {}
    for name, info in ((trial.get("toolbase") or {}).get("sources") or {}).items():
        source = (info or {}).get("source") if isinstance(info, dict) else None
        if isinstance(source, dict) and source.get("revision"):
            out[name] = str(source["revision"])[:8] + ("+" if source.get("dirty") else "")
    return out


def _review(review: dict) -> dict | None:
    if not review:
        return None
    axes = review.get("axes") or {}
    order = [a for a in review.get("axis_order") or [] if a in axes] or list(axes)
    return {
        "summary": review.get("summary"),
        "reviewer": (review.get("reviewer") or {}).get("name"),
        "axes": [{"name": a, "verdict": (axes[a] or {}).get("verdict"),
                  "question": (axes[a] or {}).get("question"),
                  "justification": (axes[a] or {}).get("justification")} for a in order],
        "origins": [{"name": key, "origin": q.get("origin", "unknown"),
                     "where": q.get("where"), "call_ids": q.get("call_ids", [])}
                    for key, q in (review.get("quantities") or {}).items() if q.get("reported")],
        "gaps": review.get("gaps") or [],
        "defects": review.get("defects") or [],
    }


class EvalReader:
    """Dashboard state for eval trials; shares the campaign reader's file cache."""

    def __init__(self, cache) -> None:
        self._cache = cache
        self._live: dict[Path, tuple[float, list[dict]]] = {}
        self._lock = threading.Lock()

    # ── one trial ───────────────────────────────────────────────────

    def trial(self, trial_dir: Path, now: float) -> dict:
        """A trial's entry in its run's cell, with the fields its row needs."""
        run = _json(self._cache, trial_dir / RUN_FILE)
        result = _json(self._cache, trial_dir / RESULT_FILE)
        record = _json(self._cache, trial_dir / TRIAL_FILE)
        review = _review(_json(self._cache, trial_dir / REVIEW_FILE))
        execution = {**(run.get("execution") or {}), **(record.get("execution") or {})}
        # Ended once a result or a trial record is written; the run file exists from the start.
        ended = bool(result or record)
        status = (result.get("execution_status") or execution.get("status")) if ended else None
        entry = {"trial_id": trial_dir.name, "seed": None, "index": None,
                 "created_at": run.get("created_at"), "revisions": _revisions(record)}
        if review:
            verdicts = [a["verdict"] for a in review["axes"]]
            entry["score"] = (round(sum(_VERDICT_SCORE.get(v, 0.0) for v in verdicts) / len(verdicts), 4)
                              if verdicts else None)
            entry["state"] = "passed" if verdicts and all(v == "pass" for v in verdicts) else "failed"
            entry["verdicts"] = {a["name"]: a["verdict"] for a in review["axes"]}
            entry["summary"] = review["summary"]
        elif ended:
            entry["state"] = "unreviewed" if status == "completed" else "crashed"
        else:
            driver = _json(self._cache, trial_dir / DRIVER_FILE)
            activity = _newest(trial_dir)
            live = _alive(driver.get("pid")) if driver else (activity or 0) > now - STALE_AFTER_S
            entry.update(state="running" if live else "interrupted",
                         started_at=run.get("created_at"), last_activity=activity)
        if entry["state"] not in ("running", "interrupted"):
            totals = record.get("totals") or {}
            entry.update(ok=entry["state"] == "passed",
                         failure_mode=None if status == "completed" else status,
                         cost_usd=totals.get("cost_usd", execution.get("cost_usd")),
                         wall_clock_s=execution.get("wall_clock_s"))
        return entry

    def detail(self, trial_dir: Path, now: float) -> dict:
        """The trial's row, in the shape a benchmark trial's row has, and its driver's log."""
        entry = self.trial(trial_dir, now)
        record = _json(self._cache, trial_dir / TRIAL_FILE)
        row = None
        if entry["state"] not in ("running", "interrupted"):
            totals, tokens = record.get("totals") or {}, (record.get("totals") or {}).get("tokens") or {}
            review = _review(_json(self._cache, trial_dir / REVIEW_FILE))
            row = {
                "trial_id": entry["trial_id"], "state": entry["state"], "ok": entry["ok"],
                "score": entry.get("score"), "failure_mode": entry["failure_mode"],
                "resolved_model": (record.get("trajectory") or {}).get("resolved_model"),
                "wall_clock_s": entry["wall_clock_s"], "cost_usd": entry["cost_usd"],
                "estimated_api_equivalent_cost_usd": totals.get("api_equivalent_cost_usd"),
                "input_tokens": tokens.get("input"), "output_tokens": tokens.get("output"),
                "tool_calls": totals.get("n_tool_calls"), "tool_errors": totals.get("n_tool_errors"),
                "tool_calls_by_name": totals.get("tool_calls_by_name") or {},
                "revisions": entry["revisions"], "review": review,
            }
        log, truncated = None, False
        path = trial_dir / DRIVER_LOG
        if path.is_file():
            from toolbench.dashboard.state import LOG_TAIL_BYTES

            with open(path, "rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                truncated = size > LOG_TAIL_BYTES
                fh.seek(max(0, size - LOG_TAIL_BYTES))
                log = fh.read().decode("utf-8", errors="replace")
        return {"trial_id": trial_dir.name, "row": row, "log": log, "log_truncated": truncated}

    def events(self, trial_dir: Path, parse_transcript, since: int = 0) -> dict:
        """The trial's messages and tool calls after the first `since` of
        them: from its transcript once that is written, and until then
        rebuilt from the native session as it grows. `next` is the count to
        ask from next, None once the transcript has been given."""
        rows = self._cache.load(trial_dir / TRANSCRIPT, parse_transcript)
        source = "transcript"
        if rows is None:
            source, rows = "events", self._live_rows(trial_dir)
        if rows is None:
            return {"source": "none", "events": [], "next": since, "more": False}
        events, n_calls = [], 0
        for r in sorted(rows, key=lambda r: r.get("t") or 0):
            if r.get("type") == "tool_call":
                n_calls += 1
                summary = r.get("result_summary") or r.get("result") or ""
                events.append({**r, "id": n_calls, "result_summary": summary})
            elif r.get("type") == "assistant" and r.get("content"):
                events.append({"type": "agent", "t": r.get("t"), "text": str(r["content"]),
                               "agent": r.get("agent_label")})
        since = max(0, since)
        return {"source": source, "events": events[since:],
                "next": None if source == "transcript" else len(events), "more": False}

    def _live_rows(self, trial_dir: Path) -> list[dict] | None:
        now = time.monotonic()
        with self._lock:
            held = self._live.get(trial_dir)
        if held and now - held[0] < LIVE_REBUILD_S:
            return held[1]
        try:
            from toolbench.external_record import build

            _, rows = build(trial_dir)
        except Exception:
            return held[1] if held else None
        with self._lock:
            self._live[trial_dir] = (now, rows)
        return rows

    # ── one run ─────────────────────────────────────────────────────

    def run_state(self, run_dir: Path, root: Path, now: float) -> dict:
        trials = sorted((self.trial(d, now) for d in trial_dirs(run_dir)),
                        key=lambda t: (t["created_at"] is None, t["created_at"] or 0, t["trial_id"]))
        for i, t in enumerate(trials):
            t["index"] = i
        from toolbench.dashboard.state import _COUNT_KEYS, RECENT_TRIALS, CampaignReader

        counts = dict.fromkeys(_COUNT_KEYS, 0)
        for t in trials:
            counts[t["state"]] += 1
        counts["planned"] = len(trials)

        first = _json(self._cache, run_dir / trials[0]["trial_id"] / RUN_FILE) if trials else {}
        records = [_json(self._cache, run_dir / t["trial_id"] / TRIAL_FILE) for t in trials]
        totals = [r.get("totals") or {} for r in records]
        models = sorted({m for r in records
                         for m in [(r.get("trajectory") or {}).get("resolved_model")] if m})
        estimates = [float(t["api_equivalent_cost_usd"]) for t in totals
                     if isinstance(t.get("api_equivalent_cost_usd"), (int, float))]
        benchmark = first.get("benchmark") or {}
        name = benchmark.get("name") or run_dir.name
        cell = CampaignReader._cell_stats({"model": ", ".join(models) or None, "condition": name,
                                           "trials": trials})
        finished = [t for t in trials if t["state"] not in ("running", "interrupted")]
        activity = [t["last_activity"] for t in trials if t.get("last_activity")]
        running = counts["running"] > 0
        reviews = [{"trial_id": t["trial_id"], "state": t["state"], "revisions": t["revisions"],
                    "verdicts": t.get("verdicts"), "summary": t.get("summary"),
                    "wall_clock_s": t.get("wall_clock_s")} for t in trials]
        run_id = run_dir.relative_to(root).as_posix() if run_dir != root else "."
        return {
            "id": run_id, "name": run_dir.name, "kind": "eval",
            "benchmark": name, "benchmark_version": benchmark.get("version"),
            "models": models,
            "created_at": _iso(trials[0]["created_at"]) if trials else None,
            "n_per_cell": None, "parallel": 1, "dry_run": False,
            "budget_usd": None,
            "spent_usd": round(sum(float(t.get("cost_usd") or 0.0) for t in totals), 4),
            "subscription": any(t.get("billing") == "subscription" for t in totals),
            "api_equivalent_usd": round(sum(estimates), 4) if estimates else None,
            "eta_s": None,
            "last_activity": max(activity) if activity else None,
            "has_summary": False,
            "counts": counts, "cells": [cell], "reviews": reviews,
            "recent": [{"trial_id": t["trial_id"], "condition": name, "model": cell["model"],
                        "score": t.get("score"), "failure_mode": t.get("failure_mode"),
                        "wall_clock_s": t.get("wall_clock_s"), "state": t["state"]}
                       for t in finished[-RECENT_TRIALS:][::-1]],
            "state": "running" if running else "finished",
            "heartbeat_at": max(activity) if running and activity else None,
            "started_at": trials[0]["created_at"] if trials else None,
            "finished_at": None, "host": None, "pid": None, "abort_reason": None, "error": None,
        }
