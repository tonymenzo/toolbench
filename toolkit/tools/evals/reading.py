"""Read a finished trial, and compare trials of one eval."""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import List, Optional

from orchestral.tools.base.field_utils import RuntimeField, StateField
from orchestral.tools.base.tool import BaseTool

from .common import ToolError, inside, ok, run_dir, run_tool, shown, trace_paths

SECTIONS = ("summary", "tool_calls", "call", "conversation", "files")


def _rows(run: Path) -> list[dict]:
    path = run / "transcript.jsonl.gz"
    if not path.is_file():
        raise ToolError("this trial has no transcript yet (it has not ended, or its records could not be built)")
    with gzip.open(path, "rt", errors="replace") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _cut(value, limit: int):
    """A value as text, cut to ``limit`` characters with what was left out."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + f"... [{len(text) - limit} more characters; read the call by its call_id for all of it]"


def _is(row: dict, agent: Optional[str]) -> bool:
    return not agent or agent in (row.get("agent"), row.get("agent_label"))


class ReadTrial(BaseTool):
    """
    Read what a trial did, from its records. Nothing is changed.

    section:
      summary       status, limits, agents with model and tool counts, tool
                    calls by name, cost, the toolkits served and their sources,
                    Tooltrace stack paths and files changed after the trial
      tool_calls    the tool calls in order: agent, name, arguments, whether
                    it succeeded, and the start of the result. Filter by
                    `agent`, `tool`, `errors_only`; page with `offset`, `limit`
      call          one tool call in full, by `call_id`
      conversation  what the agents were told and what they said, in order,
                    and the messages between them. Filter by `agent`; page
      files         the files in the trial's workspace, with sizes

    Read the workspace files themselves with your file tools, under
    <run>/workspace.
    """

    run: str = RuntimeField(description="The trial's run directory.")
    section: str = RuntimeField(description="One of: summary, tool_calls, call, conversation, files.")
    agent: Optional[str] = RuntimeField(default=None, description="Keep only this agent (its id or label).")
    tool: Optional[str] = RuntimeField(default=None, description="tool_calls: keep only calls of this tool.")
    errors_only: Optional[bool] = RuntimeField(default=False, description="tool_calls: keep only calls that failed.")
    call_id: Optional[str] = RuntimeField(default=None, description="call: the call to return in full.")
    offset: Optional[int] = RuntimeField(default=0, description="First row to return.")
    limit: Optional[int] = RuntimeField(default=40, description="Number of rows to return (at most 200).")
    max_chars: Optional[int] = RuntimeField(default=1500, description="Cut each argument set, result and message to this many characters.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        return run_tool(self._read)

    def _page(self, rows: list) -> tuple[list, dict]:
        offset = max(int(self.offset or 0), 0)
        limit = min(max(int(self.limit or 40), 1), 200)
        page = rows[offset:offset + limit]
        return page, {"total": len(rows), "offset": offset, "returned": len(page),
                      "next_offset": offset + len(page) if offset + len(page) < len(rows) else None}

    def _read(self) -> str:
        run = run_dir(self.base_directory, self.run)
        section = (self.section or "").strip()
        if section not in SECTIONS:
            raise ToolError(f"section must be one of {list(SECTIONS)}")
        cut = int(self.max_chars if self.max_chars is not None else 1500)
        if section == "summary":
            return ok(**self._summary(run))
        if section == "files":
            workspace = run / "workspace"
            if workspace.is_symlink() or not workspace.is_dir():
                raise ToolError("the trial's workspace is not a directory of its own")
            files = [{"path": p.relative_to(workspace).as_posix(), "bytes": p.stat().st_size}
                     for p in sorted(workspace.rglob("*")) if p.is_file() and not p.is_symlink()]
            page, paging = self._page(files)
            return ok(workspace=shown(self.base_directory, workspace), files=page, **paging)
        rows = _rows(run)
        if section == "call":
            if not self.call_id:
                raise ToolError("call needs a call_id (from tool_calls)")
            found = [r for r in rows if r.get("type") == "tool_call" and r.get("call_id") == self.call_id]
            if not found:
                raise ToolError(f"no tool call with call_id {self.call_id!r}")
            return ok(call=found[0])
        if section == "tool_calls":
            calls = [r for r in rows if r.get("type") == "tool_call" and _is(r, self.agent)
                     and (not self.tool or r.get("name") == self.tool)
                     and (not self.errors_only or r.get("ok") is False)]
            page, paging = self._page(calls)
            return ok(tool_calls=[{
                "t": r.get("t"), "agent": r.get("agent_label") or r.get("agent"), "name": r.get("name"),
                "call_id": r.get("call_id"), "ok": r.get("ok"), "outcome": r.get("outcome"),
                "harness_failed": r.get("harness_failed"), "args": _cut(r.get("args") or {}, cut),
                "result": _cut(r.get("result") if r.get("result") is not None else r.get("result_summary") or "", cut),
                "result_truncated": r.get("result_truncated")} for r in page], **paging)
        # conversation
        kept = []
        for r in rows:
            kind = r.get("type")
            if kind in ("assistant", "input", "system_prompt") and _is(r, self.agent):
                kept.append({"t": r.get("t"), "type": kind, "agent": r.get("agent_label") or r.get("agent"),
                             "text": _cut(r.get("content") or r.get("text") or "", cut)})
            elif kind == "message" and (not self.agent or self.agent in (r.get("from"), r.get("to"))):
                kept.append({"t": r.get("t"), "type": "message", "from": r.get("from"), "to": r.get("to"),
                             "text": _cut(r.get("body") or "", cut)})
            elif kind in ("spawn", "terminate") and _is(r, self.agent):
                kept.append({"t": r.get("t"), "type": kind, "agent": r.get("agent_label") or r.get("agent")})
        page, paging = self._page(kept)
        return ok(conversation=page, **paging)

    def _summary(self, run: Path) -> dict:
        from toolbench.external import read, workspace_changes
        from toolbench.review import trial_trace
        from .trials import state
        out = state(self.base_directory, run)
        manifest = read(run / "external-run.json")
        execution = manifest.get("execution") or {}
        out["variant"] = manifest.get("variant")
        out["models"] = execution.get("models")
        out["toolkits"] = execution.get("toolkits")
        out["role_prompt"] = execution.get("role_prompt")
        if (run / "trial.json").is_file():
            trial = read(run / "trial.json")
            out["tooltrace"] = trace_paths(self.base_directory, trial_trace(run, trial))
            totals = trial.get("totals") or {}
            out["agents"] = [{k: a.get(k) for k in ("id", "label", "parent", "depth", "engine", "model",
                                                    "n_tool_calls", "n_tool_errors", "cost_usd")}
                             for a in trial.get("agents") or []]
            out["totals"] = {k: totals.get(k) for k in ("agents", "n_tool_calls", "n_tool_errors", "tool_outcomes",
                                                        "tool_calls_by_name", "tokens", "cost_usd", "billing")}
        changes = workspace_changes(run)
        if changes and any(changes.values()):
            # Written in after the trial ended, by whoever read it: not the trial's work.
            out["workspace_changed_after_trial"] = {k: v[:20] for k, v in changes.items() if v}
        # The rubric grade, where the eval has one, is a judgement: GradeTrial gives it.
        return out


class CompareTrials(BaseTool):
    """
    Lay trials of one eval side by side, in the order given, with what
    changed between consecutive ones: the toolkit version or source revision,
    the review verdicts and in which direction, the expected quantities, the
    tools used for the first time or no longer, and the gaps and defects the
    reviews listed.

    Trials are compared only when they ran the same eval (same task, same
    expectations). One trial per version is the ordinary case: this reports
    what was recorded and computes no statistics, so one better trial is one
    better trial and not yet a trend.

    The comparison shows what the reviews found, including each quantity's
    ratio to its context value, from which the expectations can be worked
    out. It is for those who may see them, never for an agent that builds
    what is under test.

    Give `runs`, or `under` for every trial in a directory in order of start.
    """

    runs: Optional[List[str]] = RuntimeField(default=None, description="Run directories, earliest first.")
    under: Optional[str] = RuntimeField(default=None, description="A directory whose trials are all compared, in order of start.")
    allow_drift: Optional[bool] = RuntimeField(default=False, description="Compare trials of different evals anyway; the result is marked not comparable.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        def body():
            from toolbench import compare
            if bool(self.runs) == bool(self.under):
                raise ToolError("give runs, or under")
            if self.under:
                directory = inside(self.base_directory, self.under, what="under")
                if not directory.is_dir():
                    raise ToolError(f"{self.under!r} is not a directory")
                runs = compare.runs_under(directory)
                if not runs:
                    raise ToolError(f"no trials under {self.under!r}")
            else:
                runs = [run_dir(self.base_directory, r) for r in self.runs]
            result = compare.compare(runs, allow_drift=bool(self.allow_drift))
            for row in result["rows"]:
                row["run"] = shown(self.base_directory, Path(row["run"]))
            return ok(comparable=result["comparable"], text=compare.render(result),
                      changes=result["changes"],
                      unreviewed=[r["run"] for r in result["rows"] if r["review"] is None])
        return run_tool(body)
