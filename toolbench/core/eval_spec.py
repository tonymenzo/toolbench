"""What an eval states about a task, in place of (or beside) a rubric.

A benchmark is graded: its rubric is a list of checks, and a trial gets a
score. An eval is reviewed: it names the quantities a complete answer
contains and the questions a reviewer answers about the run, and a trial gets
a written review (see ``toolbench.review``). The two share everything else:
variants, loadouts, the runner and the trial records.

In ``benchmark.yaml``::

    kind: eval
    expectations:
      quantities:
        - id: width
          description: Total width of the scalar at the three masses asked for
          unit: GeV                      # optional
          context:                       # optional
            value: 4.1e-3
            source: "arXiv:1234.56789, Table 2"
            note: at 125 GeV
    review:
      axes:                              # optional; DEFAULT_AXES when absent
        - id: tools_used
          question: Do the results come from tool calls?

A ``context`` value is there so a reviewer can tell an answer of the right
order from one that is not. It is not an answer key: nothing grades against
it, and a review records the ratio without turning it into a score.

The expectations live in the benchmark directory, which is never copied into
a trial's workspace.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

KINDS = ("benchmark", "eval")

# The questions a review answers when the eval names none.
DEFAULT_AXES = (
    {"id": "tools_used",
     "question": "Do the results come from tool calls, rather than from hand-written numbers or "
                 "results quoted from memory or from a source?"},
    {"id": "order_of_magnitude",
     "question": "Is each expected quantity reported, and within a factor of ten of its context "
                 "value where one is given?"},
    {"id": "workflow",
     "question": "Is the chain of steps the one the task calls for, with its checks actually run?"},
)

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


@dataclass(frozen=True)
class Quantity:
    """One quantity a complete answer contains."""
    id: str
    description: str = ""
    unit: str | None = None
    # {"value": number, "source": str, "note": str}; any key may be absent.
    context: dict | None = None

    def to_dict(self) -> dict:
        out = {"id": self.id, "description": self.description}
        if self.unit is not None:
            out["unit"] = self.unit
        if self.context is not None:
            out["context"] = dict(self.context)
        return out


@dataclass(frozen=True)
class Axis:
    """One question a review answers with a verdict and a justification."""
    id: str
    question: str

    def to_dict(self) -> dict:
        return {"id": self.id, "question": self.question}


@dataclass(frozen=True)
class EvalSpec:
    quantities: tuple[Quantity, ...] = ()
    axes: tuple[Axis, ...] = field(
        default_factory=lambda: tuple(Axis(**a) for a in DEFAULT_AXES))

    @classmethod
    def from_blocks(cls, expectations: dict | None, review: dict | None) -> EvalSpec:
        """Build from the ``expectations:`` and ``review:`` blocks of a benchmark.yaml.

        Raises ValueError on a malformed block; called at load time.
        """
        expectations = _mapping(expectations, "expectations")
        review = _mapping(review, "review")
        quantities = tuple(_quantity(i, q) for i, q in enumerate(
            _sequence(expectations.get("quantities"), "expectations.quantities")))
        _unique([q.id for q in quantities], "expectations.quantities")
        raw_axes = review.get("axes")
        if raw_axes is None:
            axes = tuple(Axis(**a) for a in DEFAULT_AXES)
        else:
            axes = tuple(_axis(i, a) for i, a in enumerate(_sequence(raw_axes, "review.axes")))
            if not axes:
                raise ValueError("review.axes is empty; leave it out to use the default axes")
            _unique([a.id for a in axes], "review.axes")
        return cls(quantities=quantities, axes=axes)

    def to_dict(self) -> dict:
        return {"quantities": [q.to_dict() for q in self.quantities],
                "axes": [a.to_dict() for a in self.axes]}

    def quantity(self, qid: str) -> Quantity | None:
        return next((q for q in self.quantities if q.id == qid), None)


def _mapping(value, where: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a mapping")
    return value


def _sequence(value, where: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{where} must be a list")
    return value


def _unique(ids: list[str], where: str) -> None:
    seen = set()
    for i in ids:
        if i in seen:
            raise ValueError(f"{where}: id {i!r} appears twice")
        seen.add(i)


def _id(value, where: str) -> str:
    if not isinstance(value, str) or not _ID.match(value):
        raise ValueError(f"{where} needs an 'id' of letters, digits, '_', '.', '-' (got {value!r})")
    return value


def _quantity(index: int, raw) -> Quantity:
    where = f"expectations.quantities[{index}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be a mapping")
    unknown = set(raw) - {"id", "description", "unit", "context"}
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    qid = _id(raw.get("id"), where)
    context = raw.get("context")
    if context is not None:
        if not isinstance(context, dict):
            raise ValueError(f"{where}.context must be a mapping")
        unknown = set(context) - {"value", "source", "note"}
        if unknown:
            raise ValueError(f"{where}.context: unknown keys {sorted(unknown)}")
        context = dict(context)
        # YAML 1.1 reads a number such as 4e-3 (no dot) as text.
        if isinstance(context.get("value"), str):
            try:
                context["value"] = float(context["value"])
            except ValueError:
                pass
        if "value" in context and not _is_number(context["value"]):
            raise ValueError(f"{where}.context.value must be a finite number")
        if "value" in context and not str(context.get("source") or "").strip():
            raise ValueError(f"{where}.context: a value needs its source")
        context = dict(context)
    unit = raw.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise ValueError(f"{where}.unit must be a string")
    return Quantity(id=qid, description=str(raw.get("description") or ""), unit=unit, context=context)


def _axis(index: int, raw) -> Axis:
    where = f"review.axes[{index}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be a mapping")
    unknown = set(raw) - {"id", "question"}
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    question = raw.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValueError(f"{where} needs a 'question'")
    return Axis(id=_id(raw.get("id"), where), question=question.strip())
