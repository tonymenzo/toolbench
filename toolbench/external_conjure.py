"""The Hylo adapter under Hylo's name before its 0.3.0.

``toolbench external conjure`` runs :mod:`toolbench.external_hylo` on the
``conjure`` package, with that package's names: the native session under
``conjure-native/``, overflowing tool output under ``.conjure/`` and the
benchmark's ``conjure:`` block. New work uses ``toolbench external hylo``.
"""
from __future__ import annotations

from toolbench.external_hylo import CONJURE, reap  # noqa: F401  (reap is part of this module's API)
from toolbench.external_hylo import execute as _execute


def execute(run_dir, config_path, *, timeout=3600., builder=None, preflight_only=False):
    return _execute(run_dir, config_path, timeout=timeout, builder=builder,
                    preflight_only=preflight_only, flavor=CONJURE)
