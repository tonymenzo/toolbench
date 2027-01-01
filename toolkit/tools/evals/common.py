"""Shared by the eval tools: paths confined to the working directory, and results as JSON."""
from __future__ import annotations

import json
from pathlib import Path

from orchestral.tools.base.tool import ToolError as Failure


class ToolError(ValueError):
    """A refusal the agent can act on; its message is returned as the result."""


def inside(base_directory: str, path: str, *, what: str = "path") -> Path:
    """``path`` resolved against the working directory, refused if it leaves it."""
    if not isinstance(path, str) or not path.strip():
        raise ToolError(f"{what} is required")
    base = Path(base_directory).resolve()
    resolved = (base / path).resolve()
    if resolved != base and base not in resolved.parents:
        raise ToolError(f"{what} {path!r} is outside the working directory")
    return resolved


def shown(base_directory: str, path: Path) -> str:
    """A path as the agent should name it: relative to the working directory."""
    try:
        return Path(path).resolve().relative_to(Path(base_directory).resolve()).as_posix() or "."
    except ValueError:
        return str(path)


def trace_paths(base_directory: str, paths: dict) -> dict:
    """Use the same workspace paths in the lead's summary and the reviewer's template."""
    return {k: shown(base_directory, Path(v)) if v else None for k, v in paths.items()}


def ok(**fields) -> str:
    return json.dumps({"status": "ok", **fields}, indent=2, default=str)


def failed(message: str, **fields) -> Failure:
    """A failed call: a line ``Error: <message>``, which is what marks it as one
    for the agent and in a record, then the same JSON a result has."""
    body = json.dumps({"status": "error", "error": message, **fields}, indent=2, default=str)
    return Failure(f"Error: {message}\n{body}")


def run_tool(body) -> str:
    """Run a tool body, turning a refusal or a faulty input into an error result."""
    try:
        return body()
    except ToolError as exc:
        return failed(str(exc))
    except (ValueError, OSError) as exc:
        problems = getattr(exc, "problems", None)
        return failed(str(exc), **({"problems": problems} if problems else {}))


def run_dir(base_directory: str, path: str) -> Path:
    run = inside(base_directory, path, what="run")
    if not (run / "external-run.json").is_file():
        raise ToolError(f"{path!r} is not a trial: it has no external-run.json")
    return run
