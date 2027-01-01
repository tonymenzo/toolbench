# External workflows and Hylo

`toolbench external` evaluates final artifacts without requiring a Toolbench
agent harness, transcript or dashboard telemetry. It uses the same `RuleJudge`
and benchmark-local checks as ordinary runs. Scientific scripts, cards, receipts
and references required by the benchmark remain mandatory.

A task that is judged by a written review rather than a rubric is an *eval*; it
runs through the same commands. See [Evals](guides/evals.md).

## Prepare and evaluate

```sh
toolbench external prepare /path/to/benchmark /path/to/new-run --variant standard
# Run your workflow in /path/to/new-run/workspace, using prompts.json.
toolbench external evaluate /path/to/new-run --execution-status completed
```

The run directory must be new and outside the benchmark. Only the public variant
seed is copied to `workspace/`; prompts and evaluator metadata stay outside it.
`prompts.json` holds the benchmark system and user prompts. This is separation
of inputs, not an OS security boundary: isolate workers separately if required.
Checks are trusted Python, exactly as in normal Toolbench evaluation.

Use repeated `--dependency-root /path/to/shared-checks` when a benchmark imports
shared validators, contracts or reference assets outside its own directory.
For the Hepbench SM tasks, include `benchmarks/feyntable/sm_pipeline`. The evaluator
rejects changes to benchmark files, declared dependencies, prompts or seeded inputs.
Contained build symlinks (for example MadGraph include files) are recorded by
link target without traversal; a dangling link whose path stays inside the workspace
(MG5 links optional libraries it never built) is recorded as `broken`. Links leaving
the workspace, and replacements of seeded inputs, are rejected. Publication-package validators still enforce their own
stricter no-symlink contract.

It does not automatically discover arbitrary Python import dependencies.

For manual execution, `--execution-status` is an explicit operator declaration,
not proof of execution. Allowed values are completed, failed and timed_out. It
cannot overwrite an adapter's recorded status. A failed/timed-out execution can
receive diagnostic grades but cannot be accepted. Re-evaluate without that flag
to preserve execution provenance; every evaluation is retained separately.

## Hylo adapter

Install Hylo 0.4.18 or later in the same environment. It is distributed from its
[releases](https://github.com/tonymenzo/hylo/releases), not from PyPI:

```sh
pip install 'hylo[claude_agent] @ https://github.com/tonymenzo/hylo/releases/download/v0.4.27/hylo-0.4.27-py3-none-any.whl'
```

Toolbench has no extra for it, because an extra would look the name up on PyPI.
The adapter uses the existing `hylo.config`, `hylo.runner.build_runtime`
and `Runtime` APIs; no Hylo patch is required. Start from
`examples/external/hylo.yaml`, select a model and configure a Toolbase project:

```sh
toolbench external hylo /path/to/new-run --config hylo.yaml --timeout 3600
```

This command starts a real model workflow. Configuration is validated before
launch. The adapter uses the benchmark's prompts and workspace, records the
effective Hylo configuration (`hylo-config.json`), and keeps the native session under
`hylo-native/sessions/<id>/` (journal, session manifest, one event log per
agent), the same layout whichever way the trial is launched. After the run it
writes the trial record and transcript from that session (see below).
Do not embed credentials in config; use environment-backed credentials.
Token counts and cost are null unless recorded, never fabricated zeros.

Tool auto-approval defaults to on for adapter-launched runs. Set
`runtime.auto_approve: false` explicitly to retain interactive approvals. This
default is recorded in the effective configuration and does not change other
Hylo sessions or global settings.

Engine selection must be explicit rather than `auto`. For a one-worker comparison,
use max_workers=1, max_depth=0 and no spawning tools. For multi-agent variants,
grant the appropriate tools and increase those limits. The coordinator must join
its children and assemble the final artifacts before returning; returning while
children remain active or errored fails execution. Root errors, termination and
timeouts are not successful completion. Shutdown precedes evaluation.

Toolbench loadouts are not silently translated into Hylo grants. Configure
Hylo's native Toolbase loadout/authority explicitly and verify tool/skill parity
before comparing systems. The effective config and native traces retain this
information for audit. Scope and workflow instructions should live in a
benchmark variant, not a replacement root prompt hidden in execution config.

### Conjure

Hylo was named Conjure before its 0.3.0. `toolbench external conjure` runs the same
adapter on the `conjure` package (`pip install 'toolbench[conjure]'`), with that
package's names: `conjure-config.json`, `conjure-native/`, `.conjure/tool-output/`,
`execution.benchmark_conjure` and the trial schema `conjure-trial-1.0`. Runs made with
it are still read by `record`, `review` and `compare`.

## Benchmark-declared Hylo requirements

A benchmark can declare what a Hylo trial of it needs in a `hylo:` block of its
`benchmark.yaml` (paths are relative to that file and survive `extends`):

```yaml
hylo:
  runtime: hylo-runtime.yaml             # mapping layered over the operator's config
  toolbase:
    loadout: my-loadout                  # becomes the root's loadout
    profile: toolbase-loadout.yaml       # the loadout file, with its versions: pins
  preflight:
    module: preflight.py                 # check(config: dict, run: Path, params: dict) -> dict
    params: {}
  deliverable: results/answer.json       # optional: one reminder if the root stops before it exists
```

A `conjure:` block written before the rename is read by `external hylo` as well;
a benchmark that declares both is refused.

Before any model call the adapter layers the runtime overlay, writes a trial-local
Toolbase project (`<run>/.toolbase`, with the profile as its active loadout), runs from the
run directory (Toolbase resolves version pins from the project above the working
directory, not from the project Hylo is handed), then calls the preflight and writes
`<run>/preflight.json`. A failed preflight ends the trial before the model is called; its
execution is recorded as `failed` with `invalid_trial: true`, a provisioning problem rather
than an agent result. `toolbench external hylo RUN --config C --preflight-only` stops
after the preflight, leaving the run ready to execute. What was applied is recorded under
`execution.benchmark_hylo` in `external-run.json`.

## Which toolkit source a trial ran on

A toolkit installed from a package is named by its version. A toolkit linked to a source
checkout (`tb install -e`, served as `editable` or `editable-<label>`) is not: it serves
whatever the checkout holds. For every toolkit the session was served, the adapter
records under `execution.toolkits` (and `toolbase.sources` in `trial.json`):

```json
{"my-toolkit": {
  "version": "editable-dev", "linked": true, "environment_from": "1.4.0",
  "source": {"path": "/src/my-toolkit", "revision": "<git commit>", "branch": "feature",
             "dirty": false, "content_sha256": "<digest of the source files>", "files": 212},
  "changed_during_run": false}}
```

`content_sha256` covers the files git tracks or would track (ignored files left out), so
it names the code even when the checkout has uncommitted changes. The source is read
before the first model call and again after the run; `changed_during_run: true` means the
trial did not run on one state of the code, and `source_before` gives the earlier state.
To compare trials across changes to a toolkit, commit each state and serve it from a
clean checkout, so that `revision` alone names what ran.

## Records and interpretation

- `external-run.json`: benchmark identity, file hashes, seed hashes, variant, `kind`
  and `task_sha256` (one digest of the benchmark's files, dependencies, variant and
  prompts, independent of where they sit on disk: two runs are trials of the same task
  exactly when it is equal),
  execution status/timestamps, configuration identity, declared/observed root
  model metadata, and unknown usage marked null.
- `external-result.json`: latest grade, acceptance flag and artifact hashes.
- `evaluations/*.json`: append-only evaluation records.
- `reviews/*.json`, `external-review.json`: written reviews of the run, every one
  kept, and the latest (see [Evals](guides/evals.md)).
- `hylo-native/`: native traces, separate from grading metadata. Tool outputs
  too long for an agent's context, which Hylo writes into the agent's sandbox
  (`.hylo/tool-output/`), are moved here (`hylo-native/tool-output/`) after
  the run, so the graded workspace holds the agents' work alone.
- `trial.json`: what the trial ran and what it cost. Per agent: label, parent and
  depth, engine and model, `access` (`api` or `subscription`), tokens
  (`input` including cached tokens, `output`, `cache_read`, `cache_creation`),
  `cost_usd` (spend) and `api_equivalent_cost_usd`, the toolkits it was spawned
  with and every grant, tool-call counts by name, turns. In total: the same sums,
  with `billing` (`api`, `subscription` or `mixed`); spend counts API-billed agents
  only, and a total is null when any part is unknown. Also the Toolbench version
  and git revision, Hylo and package versions, the pinned profile, the
  toolkits Toolbase served and the source of each, the preflight report and
  execution timings.
- `transcript.jsonl.gz`: every agent's events in time order. `tool_call` rows
  carry Toolbench's transcript fields (`name`, `args`, `ok`, `t`,
  `result_summary`) plus `agent`, `call_id`, the full `result` and, when the
  result was cut for the context, where the whole output is. Replies, inputs,
  messages between agents, spawns, grants and terminations are rows too, and a
  Codex agent's web searches carry the results Codex returned (from its rollout
  file). The audit scripts that read a Toolbench trial's transcript read this one.

`toolbench external record RUN` rebuilds `trial.json` and the transcript from
the native session, for runs made before the adapter wrote them. Sessions
recorded before the runtime journaled call ids, cache tokens and access are
read too: results pair with calls in order, tokens come from the usage events
(cache unknown), and access is inferred where the engine settles it
(`access_source: inferred`).

**Acceptance is separate from score.** In particular, a zero-weight certification
stage can fail while the diagnostic score is 1.0. Acceptance requires completed
execution and every rubric stage passing. This preserves Hepbench's draft-reference
gates. Missing trajectories make tool-use diagnostics *unobserved*, not unused.
An eval without a rubric has no grade and no acceptance (`grade: null`,
`accepted: null`); `evaluate` then records the execution status and the artifacts.

These are standalone external-run records. The existing live Toolbench
dashboard does not yet consume them. The CLI prints
execution status, stage grades, score and acceptance; a future dashboard reader
can consume these small records without loading native agent traces.

The tests use Hylo's real runtime with a scripted engine, covering
success, errors and timeout. An archived scalar reference package also passes
through external preparation/evaluation with all seven original rubric stages.
That is an artifact replay, not a newly generated agent result. A live-model
Hylo campaign is the next integration test, not evidence already established.
