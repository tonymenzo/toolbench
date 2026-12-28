"""Define an eval and check one."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from orchestral.tools.base.field_utils import RuntimeField, StateField
from orchestral.tools.base.tool import BaseTool

from .common import ToolError, inside, ok, run_tool, shown

VARIANT = "standard"


def describe(base_directory: str, directory: Path) -> dict:
    """What an eval directory declares, loaded the way a trial loads it."""
    from toolbench.core.benchmark import YamlBenchmark
    benchmark = YamlBenchmark(str(directory))
    spec = benchmark.eval_spec
    variant = benchmark.get_variant(benchmark.default_variant)
    seed = variant.template_dir
    return {
        "eval": shown(base_directory, directory), "name": benchmark.name, "version": benchmark.version,
        "kind": benchmark.kind, "graded": benchmark.graded,
        "variants": sorted(benchmark.variants),
        "task": variant.read_user_prompt(),
        "system_prompt": variant.read_system_prompt() or None,
        "quantities": [q.to_dict() for q in spec.quantities] if spec else [],
        "axes": [a.to_dict() for a in spec.axes] if spec else [],
        "seed_files": sorted(p.relative_to(seed).as_posix() for p in Path(seed).rglob("*") if p.is_file())
        if seed and Path(seed).is_dir() else [],
    }


class DefineEval(BaseTool):
    """
    Write an eval: a task, what a complete answer to it contains, and the
    questions a reviewer answers about a run of it.

    An eval is judged by a written review, not by checks, so it needs no
    answer key. Give each expected quantity an id and a description; give a
    `context` value only when you have one from a source, as
    {"value": number, "source": "where it comes from"}. A context value lets a
    reviewer tell an answer of the right order from one that is not; nothing
    is graded against it.

    The task is the whole user prompt of a trial. Write it as the request a
    user would make: say what is wanted, not how to do it, and name no tool.
    Leave `system_prompt` empty to test a system with the prompt it already
    has.

    The eval directory is never copied into a trial; a trial sees the task
    and the seed files only. An eval is not edited once written: its trials
    are tied to its files, and a changed task or changed expectations make a
    different eval whose trials do not compare with the old ones. Write the
    changed one in a new directory, with a new version.

    Returns the eval as a trial will load it.
    """

    eval_dir: str = RuntimeField(description="Directory to write the eval in, relative to the working directory, e.g. 'evals/scalar_width'.")
    name: str = RuntimeField(description="Short name of the eval: letters, digits, '-' and '_'.")
    task: str = RuntimeField(description="The user prompt of a trial, in full.")
    quantities: List[Dict[str, Any]] = RuntimeField(
        description="Expected quantities: [{\"id\": ..., \"description\": ..., \"unit\": optional, "
                    "\"context\": optional {\"value\": number, \"source\": text, \"note\": optional}}].")
    description: Optional[str] = RuntimeField(default=None, description="One sentence on what the eval is for.")
    version: Optional[str] = RuntimeField(default="1", description="Version of the eval. Change it when the task or expectations change.")
    system_prompt: Optional[str] = RuntimeField(
        default=None, description="System prompt for the trial. Leave empty to keep the tested system's own prompt.")
    axes: Optional[List[Dict[str, Any]]] = RuntimeField(
        default=None, description="Review questions, [{\"id\": ..., \"question\": ...}]. Leave empty for the three defaults: "
                                  "tools_used, order_of_magnitude, workflow.")
    seed_files: Optional[Dict[str, str]] = RuntimeField(
        default=None, description="Files a trial starts with: {path in the trial's workspace: file in the working directory to copy}.")
    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        return run_tool(self._define)

    def _define(self) -> str:
        from toolbench.core.eval_spec import EvalSpec
        target = inside(self.base_directory, self.eval_dir, what="eval_dir")
        name = (self.name or "").strip()
        if not name or not all(c.isalnum() or c in "-_" for c in name):
            raise ToolError("name must be letters, digits, '-' and '_'")
        if not (self.task or "").strip():
            raise ToolError("task is required: the user prompt of a trial")
        version = str(self.version or "1").strip()
        expectations = {"quantities": list(self.quantities or [])}
        review = {"axes": list(self.axes)} if self.axes else None
        EvalSpec.from_blocks(expectations, review)   # refuse a malformed eval before writing anything
        if not expectations["quantities"]:
            raise ToolError("an eval names at least one expected quantity")

        seeds = {}
        for inner, source in (self.seed_files or {}).items():
            src = inside(self.base_directory, source, what="seed file")
            if not src.is_file():
                raise ToolError(f"seed file {source!r} does not exist")
            rel = Path(inner)
            if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                raise ToolError(f"seed path {inner!r} must be a relative path inside the workspace")
            seeds[rel] = src

        if (target / "benchmark.yaml").exists():
            raise ToolError(f"{self.eval_dir!r} already holds an eval, and an eval is not edited once written. "
                            "Write the changed one in a new directory, with a new version.")
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise ToolError(f"{self.eval_dir!r} exists and is not an empty directory")

        # Built beside its place and moved in whole, so a failure leaves nothing behind.
        made = [p for p in [target.parent, *target.parent.parents] if not p.exists()]   # deepest first
        target.parent.mkdir(parents=True, exist_ok=True)
        building = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
        written = False
        try:
            # A temporary directory is private to its owner; an eval is read by whoever runs trials.
            umask = os.umask(0)
            os.umask(umask)
            building.chmod(0o777 & ~umask)
            variant = building / "variants" / VARIANT
            variant.mkdir(parents=True)
            document = {"name": name, "version": version, "kind": "eval", "default_variant": VARIANT}
            if (self.description or "").strip():
                document["description"] = self.description.strip()
            document["expectations"] = expectations
            if review:
                document["review"] = review
            (building / "benchmark.yaml").write_text(
                yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100))
            spec = {"name": VARIANT, "user_prompt_file": "user.md"}
            (variant / "user.md").write_text(self.task.strip() + "\n")
            if (self.system_prompt or "").strip():
                (variant / "system.md").write_text(self.system_prompt.strip() + "\n")
                spec["system_prompt_file"] = "system.md"
            if seeds:
                spec["sandbox"] = {"template_dir": "seed"}
                for rel, src in seeds.items():
                    (variant / "seed" / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, variant / "seed" / rel)
            (variant / "variant.yaml").write_text(yaml.safe_dump(spec, sort_keys=False))
            describe(self.base_directory, building)      # it loads as a trial will load it
            os.replace(building, target)                 # over an empty directory, in one step
            written = True
        except OSError as exc:
            raise ToolError(f"the eval could not be written: {exc}") from exc
        finally:
            shutil.rmtree(building, ignore_errors=True)
            if not written:
                for p in made:                           # the directories this call made, if still empty
                    try:
                        p.rmdir()
                    except OSError:
                        break
        return ok(**describe(self.base_directory, target))


class CheckEval(BaseTool):
    """
    Load an eval the way a trial loads it and report what it declares: its
    task, expected quantities, review questions and seed files. Use it to read
    an eval someone else wrote, or to confirm one is well formed.
    """

    eval_dir: str = RuntimeField(description="The eval's directory, relative to the working directory.")

    base_directory: str = StateField(description="Working directory")

    def _run(self) -> str:
        def body():
            target = inside(self.base_directory, self.eval_dir, what="eval_dir")
            if not (target / "benchmark.yaml").is_file():
                raise ToolError(f"{self.eval_dir!r} holds no eval (no benchmark.yaml)")
            return ok(**describe(self.base_directory, target))
        return run_tool(body)
