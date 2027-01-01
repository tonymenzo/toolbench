"""Judge a finished trial: a written review, and the rubric grade where the eval has one."""
from __future__ import annotations

from typing import Any, Dict

from orchestral.tools.base.field_utils import RuntimeField, StateField
from orchestral.tools.base.tool import BaseTool

from .common import ToolError, ok, run_dir, run_tool, shown, trace_paths


class ReviewTemplate(BaseTool):
    """
    The review document for a finished trial, empty, with the eval's review
    questions and expected quantities (and their context values) and the
    trial's facts beside it. Start with run.tooltrace for the trial's own
    Tooltrace stack. Check the calls and commands against the transcript.
    Fill the `review` part and give it to
    SubmitReview.

    This shows the eval's expectations. It is for the reviewer, never for an
    agent that builds or runs what is under test.
    """

    run: str = RuntimeField(description="The trial's run directory.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        def body():
            from toolbench import review
            run = run_dir(self.base_directory, self.run)
            template = review.template(run)
            for key in ("directory", "workspace"):
                template["run"][key] = shown(self.base_directory, template["run"][key])
            if "tooltrace" in template["run"]:
                template["run"]["tooltrace"] = trace_paths(self.base_directory, template["run"]["tooltrace"])
            return ok(**template)
        return run_tool(body)


class SubmitReview(BaseTool):
    """
    Record the written review of a finished trial.

    A review answers every review question of the eval with a verdict (pass,
    partly, fail) and a justification that points at what in the run shows
    it; gives, for every expected quantity, the value the run reports and
    where, or says it is not reported; lists the steps no tool covered
    (gaps) and the tool faults met (defects), each with a severity
    (blocking, major, minor); and ends with a summary.

    Judge the run from its records and its workspace, not from its own
    account of itself. A number counts as coming from a tool only if a tool
    call in the transcript returned it. Set origin to tool, script, manual,
    mixed or unknown. For tool and mixed give call_ids of successful production
    calls. Verify the value in the result. A separate check is not production.

    The review is checked against the eval and every fault is returned at
    once. It is refused for a trial that has not ended, and from an agent
    that took part in the trial. Every review is kept; a later one does not
    replace an earlier one.

    The document is the `review` part of ReviewTemplate's result:
      {"reviewer": {"name": ..., "kind": "agent"},
       "axes": {"<axis id>": {"verdict": ..., "justification": ...}, ...},
       "quantities": {"<id>": {"value": number, "unit": ..., "where": ...}
                              or {"reported": false, "note": ...}, ...},
       "gaps": [{"step": ..., "done_instead": ..., "proposed_tool": optional, "severity": ...}],
       "defects": [{"tool": ..., "description": ..., "call_id": optional, "severity": ...}],
       "withheld_result_used": {"used": true/false, "note": ...},
       "summary": ...}
    """

    run: str = RuntimeField(description="The trial's run directory.")
    review: Dict[str, Any] = RuntimeField(description="The filled review document.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        def body():
            from toolbench import review
            run = run_dir(self.base_directory, self.run)
            record = review.submit(run, self.review)   # the document, or the filled template whole
            return ok(review_id=record["review_id"], run=shown(self.base_directory, run),
                      axes={k: v["verdict"] for k, v in record["axes"].items()},
                      quantities={k: ({"reported": False} if not v.get("reported") else
                                      {kk: v.get(kk) for kk in ("value", "unit", "ratio", "within_factor_ten", "comparison")
                                       if v.get(kk) is not None})
                                  for k, v in record["quantities"].items()},
                      gaps=len(record["gaps"]), defects=len(record["defects"]),
                      reviews_of_this_trial=len(review.reviews(run)))
        return run_tool(body)


class GradeTrial(BaseTool):
    """
    Grade a finished trial's artifacts with the eval's rubric, when it has
    one, and record the result. For an eval without a rubric this records the
    execution status and the artifacts and returns no grade: such a trial is
    judged by its review.

    Grading again later is allowed and each grading is kept. It is refused if
    the eval's files or the trial's seeded inputs have changed since the trial
    was prepared.
    """

    run: str = RuntimeField(description="The trial's run directory.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        def body():
            from toolbench.external import evaluate
            run = run_dir(self.base_directory, self.run)
            if (run / ".execution-lock").exists():
                raise ToolError("the trial is still running")
            result = evaluate(run)
            grade = result.get("grade")
            return ok(run=shown(self.base_directory, run), execution_status=result["execution_status"],
                      graded=result.get("graded", True), accepted=result["accepted"],
                      score=grade.get("score") if grade else None,
                      stages=grade.get("stage_grades") if grade else None)
        return run_tool(body)
