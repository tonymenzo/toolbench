"""Which source a served toolkit came from.

A toolkit installed from a package has a version, and the version names its
content. A toolkit linked to a source checkout (``tb install -e``) does not:
its slot is named ``editable`` or ``editable-<label>`` and serves whatever the
checkout holds at that moment. Two trials on such a link are comparable only
if the record says what the checkout held, so for a linked toolkit this module
records the checkout's git revision, whether it had uncommitted changes, and a
digest of its content.

Nothing here raises: a toolkit whose slot or source cannot be read is recorded
with what is known and an ``error``.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

_SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules"}


def _git(path: Path, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for part in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(part)
    return h.hexdigest()


def _files(root: Path) -> list[str]:
    """The files that make up the source: what git tracks or would track
    (ignored files left out), or every file when the source is not a
    repository. Paths are relative to ``root``."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is not None:
        listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
        if listed is not None:
            return sorted(p for p in listed.split("\0") if p)
    out = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        if p.is_file() or p.is_symlink():
            out.append(rel.as_posix())
    return sorted(out)


def content_digest(root: Path) -> tuple[str, int]:
    """One digest over the source's files (path and content of each), and their number.

    A symlink contributes its target text, never the file it points to; a
    listed file that is missing (deleted but still tracked) contributes its
    absence; a nested repository or submodule contributes the digest of its
    own files.
    """
    root = Path(root)
    h = hashlib.sha256()
    names = _files(root)
    for name in names:
        p = root / name
        if p.is_symlink():
            entry = "link:" + str(p.readlink())
        elif p.is_dir():
            # A nested repository or submodule: git lists it as one entry.
            entry = "tree:" + content_digest(p)[0]
        elif p.is_file():
            entry = _file_digest(p)
        else:
            entry = "missing"
        h.update(name.encode() + b"\0" + entry.encode() + b"\n")
    return h.hexdigest(), len(names)


def source_identity(path: str | Path) -> dict:
    """Revision, cleanliness and content of a source checkout."""
    root = Path(path)
    out: dict = {"path": str(root)}
    if not root.is_dir():
        out["error"] = "source directory not found"
        return out
    revision = _git(root, "rev-parse", "HEAD")
    out["revision"] = revision
    if revision is not None:
        out["branch"] = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
        status = _git(root, "status", "--porcelain", "--", ".")
        out["dirty"] = bool(status) if status is not None else None
    try:
        out["content_sha256"], out["files"] = content_digest(root)
    except OSError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _slot(name: str, version: str) -> Path | None:
    try:
        from toolbase.envs.paths import cache_dir
    except Exception:
        return None
    try:
        return Path(cache_dir(name, version))
    except Exception:
        return None


def toolkit_identity(name: str, version: str | None) -> dict:
    """What is known about one served toolkit: its version, and for a linked
    checkout the source it points at."""
    out: dict = {"version": version, "linked": None}
    if not version:
        return out
    slot = _slot(name, str(version))
    if slot is None or not slot.is_dir():
        out["error"] = "toolkit slot not found"
        return out
    meta = {}
    try:
        meta = json.loads((slot / ".tb_meta.json").read_text())
    except (OSError, ValueError):
        pass
    out["linked"] = bool(meta.get("editable"))
    if meta.get("environment"):
        out["environment"] = meta["environment"]
    if meta.get("env_from"):
        out["environment_from"] = meta["env_from"]
    if out["linked"]:
        source = meta.get("source_path")
        out["source"] = source_identity(source) if source else {"error": "no source path recorded"}
    return out


def identities(versions: dict | None) -> dict:
    """``{toolkit: identity}`` for a ``{toolkit: version}`` mapping."""
    return {name: toolkit_identity(name, version)
            for name, version in sorted((versions or {}).items())}


def pinned_versions(run: Path) -> dict:
    """The ``versions:`` pins of the trial-local Toolbase project's loadouts."""
    import yaml
    pins: dict = {}
    for path in sorted((Path(run) / ".toolbase" / "loadouts").glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text()) or {}
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(data.get("versions"), dict):
            pins.update({str(k): str(v) for k, v in data["versions"].items()})
    return pins


def loadout_toolkits(run: Path) -> set[str]:
    """The toolkits the trial-local Toolbase project's loadouts name."""
    import yaml
    names: set[str] = set()
    for path in sorted((Path(run) / ".toolbase" / "loadouts").glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text()) or {}
        except (OSError, yaml.YAMLError):
            continue
        for key in ("toolkits", "versions"):
            if isinstance(data.get(key), dict):
                names.update(str(k) for k in data[key])
        if isinstance(data.get("include"), list):
            names.update(str(k) for k in data["include"])
    return names


def served_versions(run: Path, flavor) -> dict:
    """``{toolkit: version}`` as the session's manifest recorded Toolbase serving them."""
    sessions = Path(run) / flavor.native / "sessions"
    for folder in sorted(p for p in sessions.glob("*") if p.is_dir()):
        try:
            manifest = json.loads((folder / "manifest.json").read_text())
        except (OSError, ValueError):
            continue
        toolkits = (manifest.get("toolbase") or {}).get("toolkits")
        if isinstance(toolkits, dict):
            # The session's manifest lists every toolkit installed on the
            # machine. A trial with its own loadout is served that loadout's
            # toolkits; the others are not part of what ran.
            named = loadout_toolkits(run)
            return {str(k): (str(v) if v is not None else None) for k, v in toolkits.items()
                    if not named or str(k) in named}
    return {}


def served_toolkits(run: Path, flavor, before: dict | None = None) -> dict:
    """Identity of every toolkit the session was served, after the run.

    ``before`` is :func:`identities` of the pinned toolkits taken before the
    first model call. A linked source whose content differs between the two
    is marked ``changed_during_run``: the trial did not run on one state of
    the code.
    """
    after = identities(served_versions(run, flavor) or pinned_versions(run))
    for name, identity in after.items():
        earlier = ((before or {}).get(name) or {}).get("source") or {}
        now = identity.get("source") or {}
        if earlier.get("content_sha256") and now.get("content_sha256"):
            identity["changed_during_run"] = earlier["content_sha256"] != now["content_sha256"]
            if identity["changed_during_run"]:
                identity["source_before"] = {k: earlier.get(k) for k in ("revision", "dirty", "content_sha256")}
    return after
