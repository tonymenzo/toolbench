# Changelog

All notable changes to `toolbench` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/), and this project adheres to [Semantic Versioning](https://semver.org/).

---

## [Unreleased]

---

## [0.13.4] — 2026-12-31

### Added

- Trial transcripts retain the harness failure flag alongside tool result outcomes.
  Reviews can cite producing call IDs and distinguish tool, script, manual and mixed
  results. The dashboard shows the recorded origins and the outcome of failed calls.
- ReadTrial and ReviewTemplate point to the trial's own Tooltrace stack, including
  recorded tool calls and commands when available.
- The evaluation toolkit 0.1.3 requires Toolbench 0.13.4 or later and uses Hylo 0.4.27.

---

## [0.13.3] — 2026-12-29

### Fixed
- Dashboard: a trial's overview scrolls inside its panel. A long one (a review with many gaps) ran
  on under the status bar.
- Dashboard: a verdict and the axis it belongs to are set apart in a trial's review.

### Changed
- Dashboard: the matrix legend opens from the word `legend` under the matrix and takes no room
  until then.

---

## [0.13.2] — 2026-12-29

### Added
- The dashboard shows eval trials (`toolbench external run`, the toolkit's `StartTrial`). A
  directory with trials beneath it is a run, a trial a square, in the order they started, with
  its state from the review: every axis passed, not every axis, or not reviewed yet. A running
  trial's activity is read from its session as it is written. A trial's overview carries the
  review (summary, each axis with its reason, gaps, tool defects) and the revision of each
  toolkit it ran on.
- A `reviews` view for a run of eval trials: one row a trial, with its revision, a column for each
  axis and the review's summary.
- The dashboard can be drawn inside another program's page. `toolbench.dashboard.assets()` names
  its stylesheet and script, `CampaignReader` reads a directory, `answer(reader, route, query)`
  replies to what the page asks, and `ToolbenchDashboard.mount(container, {api, css, theme})`
  draws it in a shadow root in the host's colours, sized to its container. toolbench's own page
  mounts the same script and is unchanged.

---

## [0.13.1] — 2026-12-29

### Fixed

- **Toolkit: a tool's failure is a failed call (toolkit 0.1.1).** The eval tools returned a refusal or a faulty input as `{"status": "error"}` JSON, which an agent framework and a trace record as a successful call. They now return a failure whose text opens with `Error: <message>`, followed by the same JSON. 
- **A reported pure number is compared with its context value however its unit is written.** A review that gave `"unit": "1"` for a quantity the eval states without a unit was answered "not compared", and the quantity dropped out of the comparison of trials. An empty unit, `1` and `dimensionless` are the same unit.
- **A trial's summary names workspace files changed after the trial ended.** `ReadTrial` with `section: summary` compares the workspace with the trial's first evaluation and lists files added, removed or changed since, under `workspace_changed_after_trial`. A trial is judged from its workspace, and a reader who writes in it leaves files that are not the trial's work.

---

## [0.13.0] — 2026-12-27

Evals: tasks judged by a written review instead of a rubric, run through the external
pipeline, with the runs of one eval compared across toolkit versions. Hylo trials under
Hylo's own name. Nothing changes for ordinary runs or for existing benchmarks.

### Added

- **Evals** (`kind: eval` in `benchmark.yaml`): the rubric becomes optional, and
  `expectations.quantities` (each with an optional sourced `context` value) and
  `review.axes` say what a complete answer contains and what a reviewer answers.
  Expectations stay in the benchmark directory and never reach a trial's workspace.
  `toolbench external evaluate` on an eval without a rubric records the execution status
  and artifacts with `grade: null`, `accepted: null`; `toolbench run` refuses it with
  where to run it instead.
- **`toolbench external review`**: a written review of a finished run. `--template`
  prints the document for the run with the eval's axes and quantities and the run's
  facts; `--file` validates it against the eval (every fault reported at once) and
  stores it in `reviews/<id>.json` and `external-review.json`. Each expected quantity
  gets its ratio to the context value; no score is derived.
- **`toolbench external compare`**: runs of one task side by side (execution, model,
  tool calls, cost, toolkits, grade, review) and the changes between consecutive runs.
  Runs whose task differs are refused unless `--allow-drift`.
- **`task_sha256`** in `external-run.json`: one digest of the benchmark's files,
  dependencies, variant and prompts, independent of their location on disk.
- **Hylo trials** (`toolbench external hylo`; Hylo 0.4.18 or later, installed from its
  releases, with no extra for it since it is not on PyPI): the adapter on
  the `hylo` package, with `hylo-native/`, `hylo-config.json`, `.hylo/tool-output/`,
  the benchmark block `hylo:` and the trial schema `hylo-trial-1.0`.
- **Toolkit sources in the trial record**: for every toolkit a Hylo session was
  served, `execution.toolkits` (and `toolbase.sources` in `trial.json`) gives its
  version and, for a linked source checkout, the git revision, whether it had
  uncommitted changes and a digest of its content, read before and after the run
  (`changed_during_run`).
- **The system under test as an operator input**: `toolbench external hylo
  --toolbase-profile FILE [--toolbase-loadout NAME]` serves the root that loadout in
  place of the benchmark's, so one task runs on successive toolkit versions with an
  unchanged `task_sha256`. A variant with no system prompt keeps the configured root
  prompt (`execution.role_prompt`), for a system whose own prompt is under test.
- **`--max-cost-usd`** on `external hylo`: stops the trial once the session's recorded
  spend reaches it (`execution.stopped_by: cost_limit`). An engine a subscription pays for
  bills nothing, so it is counted at what its tokens would cost at API prices
  (`execution.cost_limit_basis: api_equivalent`). `execution.cost_limit_enforced` is false
  when the engines reported neither, so the limit was never in force.
- Old runs of a benchmark that names a `checks:` module do not compare with new runs of it:
  the module now enters the task digest.
- **`references`** in `external-run.json`: digests of the files a benchmark names by
  path (`checks`, `ground_truth.dir`, the `hylo:` block's files), which may sit outside
  its directory. They are part of `task_sha256` when there are any, and their drift is
  refused.
- **A Toolbase toolkit** in `toolkit/` (`tb install -e toolkit`): `DefineEval`,
  `CheckEval`, `StartTrial`, `TrialStatus`, `StopTrial`, `ListTrials`, `ReadTrial`,
  `CompareTrials`, `ReviewTemplate`, `SubmitReview`, `GradeTrial`, in four bundles
  (`define`, `run`, `read`, `judge`) so that roles can be kept apart by grants, with
  the skill `running_evals`. `run` and `read` show neither an eval's expectations nor a
  judgement of a trial; `CompareTrials` is in `define` and `judge`. An eval is written
  whole or not at all and is not edited afterwards. A trial's process is identified by
  its pid and start time before it is signalled. The toolkit setting
  `trial_workspace_files` names a directory copied into every trial workspace, for what
  the operator decides, such as agent settings that confine its shell (beside the seed files, never in place of
  one), and `trial_toolkits`
  the loadout a trial is served when `StartTrial` is given none. `TrialStatus` lists
  `source_warnings` for a linked toolkit that was not one committed state.
- `examples/eval_minimal`, and the guide `userdocs/guides/evals.md`.

### Changed

- `toolbench external conjure` remains, as the same adapter on the `conjure` package
  (Hylo before its 0.3.0) with that package's names. A `conjure:` benchmark block is
  read by `external hylo` too; declaring both blocks is refused.
- `examples/external/conjure.yaml` is now `examples/external/hylo.yaml`.
- Benchmark and workspace inventories leave out `.DS_Store`, `Thumbs.db` and
  `desktop.ini`, so opening a benchmark directory in a file browser is no longer drift.

## [0.12.0] — 2026-10-22

Workflows outside Toolbench's harnesses, graded with the benchmark's own checks, and Conjure
trials that record what every agent ran and what it cost. Nothing changes for ordinary runs.

### Added

- **`toolbench external`**: prepare a benchmark run for a workflow outside Toolbench's
  harnesses, and grade its artifacts with the benchmark's own checks
  (`prepare`, `evaluate`), with benchmark, prompt, dependency and seed drift refused.
- **Conjure trials** (`toolbench external conjure`): one Conjure root workflow on the
  benchmark's prompts and workspace, with the benchmark's declared runtime overlay,
  pinned trial-local Toolbase loadout and preflight; a failed preflight marks the trial
  invalid before any model call. Processes left in the workspace are stopped before
  grading, and a root that stops before the declared deliverable is reminded once.
- **Conjure trial records.** After the run the adapter writes `trial.json` (per agent:
  engine, model, API or subscription access, tokens with the cache, spend and
  API-equivalent cost, toolkits and grants, tool calls; versions, the pinned and served
  toolkits, timings) and `transcript.jsonl.gz` (every agent's tool calls with full
  arguments and results, replies, messages, spawns and grants, Codex web searches with
  their results). `toolbench external record RUN` rebuilds them from the native session.
  The native session has one layout whichever way the trial is launched, and tool
  outputs too long for the context are moved out of the graded workspace.
- **`toolbench[conjure]`** installs Conjure 0.2.14 or later for the Conjure adapter.

### Changed

- **Codex trials no longer see the account's apps.** `codex exec` served the logged-in
  ChatGPT account's apps (connectors) beside the loadout's tools, and a per-trial
  `CODEX_HOME` did not drop them; every first turn and resume now passes
  `-c features.apps=false`.

## [0.11.0] — 2026-10-01

A live view of what the agent is doing. Each trial now streams its tool calls, messages and
recovery turns to `events.jsonl` as they happen, and the dashboard's log tab shows them as
they land, each call expandable to its full input and output, over a per-tool timeline.
Campaigns get a run strip in place of the picker. Nothing touching grading.

### Added

- **`trials/<id>/events.jsonl`**, written live by every runtime: a `tool_start` when a call
  begins, a `tool_call` (the transcript's fields plus the start's `id`) when it returns,
  the agent's messages, and recovery turns as the runner injects them. Like `status.json`
  it is for monitoring only: nothing that grades or aggregates reads it, `toolbench export`
  leaves it out, and a failure to write it never fails the trial. `transcript.jsonl.gz`
  stays the authoritative record.
- **Dashboard log tab: the trial's activity, live.** Agent messages and tool calls in
  order; a call appears with a spinner when it starts and fills in when it returns, and
  expands to its full input and output (results as recorded, capped at 1000 characters). A
  timeline above draws one lane per tool with each call spanning its duration, failures in
  red and recovery turns as dashed rules; click a lane to narrow the feed to that tool.
  Polling reads only what was appended since the last poll, so a long trial costs no more
  to watch than a short one. Trials recorded before `events.jsonl` show their transcript
  once finished; **raw** shows `console.log` as written.
- **Campaign run strip.** The run picker is replaced by one circle per run: the ring is its
  progress in its state colour (a live run's ring has an orbiting sweep), the fill its mean
  reach. As many as fit are shown; a **+N** button opens a filterable list of every run.

### Changed

- **Agent messages are recorded from every runtime.** The `claude_code` and `codex`
  runtimes now forward the agent's text, and orchestral's is captured without `--verbose`,
  so `console.log` carries `[agent]` lines in quiet runs too.
- Dashboard trial squares are larger (22px, from 18px), and the overview's per-tool counts
  open the log filtered to that tool.

### Upgrading

No action needed; scores, reach, pass@k and pass^k are unchanged. Runs started with 0.11.0
write one extra file per trial (`events.jsonl`, about the size of the uncompressed
transcript). Runs from earlier versions still open in the dashboard.

## [0.10.0] — 2026-09-30

Campaigns, and an MCP preflight that cannot pass vacuously. Group a multi-benchmark
campaign with `--campaign` and watch it from one dashboard; the preflight that guards
`claude_code` / `codex` tools arms now fails when it has nothing to verify, checks the
project the trials will actually use, and runs on `resume` too. Nothing touching grading.

### Added

- **`run --campaign NAME`** groups runs, typically one per benchmark, under
  `runs/campaigns/NAME/`, and the manifest records the campaign. Runs resolve by nested id
  (`--run-id campaigns/NAME/<id>`, printed at start), so `resume`, `regrade` and `export`
  need nothing new. **`toolbench dashboard --campaign NAME`** watches the whole campaign:
  the top-bar picker lists each run's benchmark, progress and state.

### Fixed

- **The MCP preflight could pass when the tools loadout had not resolved** (#42). With
  resolution failed, it expected no tools, so "no tools missing" printed `MCP preflight
  OK` while the manifest recorded the error, and the tools arm would have run without its
  tools. A failed resolution, or one that recorded no toolbase tools, now fails the
  preflight. The check also ran `toolbase serve` from the benchmark directory, while a
  trial's server runs in its sandbox under `<cwd>/runs/`; it now starts from the run
  directory, so it checks the `.toolbase/` the trials will actually find. Each check is
  recorded in the manifest's `mcp_preflight` section, with the directory it ran from.
- **`resume` skipped the MCP preflight**, so a resume from another directory, or after
  the environment drifted, could run tools arms without their tools. It now runs the same
  check against the resolution the run recorded, before rewriting anything on disk.
- **A loadout's `project_root` was silently ignored by the `claude_code` and `codex`
  runtimes** while in-process resolution honoured it, so the two could serve different
  projects. `toolbase serve` has no project-root option, so such a run is now refused
  with an explanation. `run` and `resume` also print the toolbase project the trials will
  use (by toolbase's own lookup), and record it with each preflight check.

### Upgrading

No action needed for runs launched from the project that holds `.toolbase/`; scores, reach,
pass@k and pass^k are unchanged. Two setups that previously ran tools arms without their
tools now stop at the preflight instead, before spending anything: launching from outside
the project, and a `claude_code` / `codex` loadout that sets `project_root:` (remove it and
launch from that project). `resume` now runs the same check.

## [0.9.0] — 2026-09-30

Watch a run live. A read-only browser dashboard for a run in progress, and an integrity
scan that flags a leaking trial as it lands instead of at the end. Nothing touching
grading; new files in run directories are observational and stay out of `export`.

### Added

- **`toolbench dashboard [TARGET]`**: a read-only live view of a run in the browser.
  With no target it opens the most recently started run; given a directory of runs it
  adds a run picker. It shows:
  - a trial matrix per cell: queued, running, reach-shaded, crashed (scored 0), excluded
    (not scored), integrity-quarantined, interrupted; cell reach and pass counts follow
    `summary.txt`'s scoring;
  - a docked trial inspector that follows the active trial: its result and live log, its
    exact prompts, and its sandbox as a live tree marked against its starting state
    (`+` added, `~` modified, `-` deleted), headed by the agent's feedback before and
    after grading when the harness collects it;
  - recent completions, and `summary.txt` once the run finalizes;
  - a status bar with progress, reach, spend and ETA (subscription runs: $0.00 spent
    plus an estimated API equivalent, as in the summary).

  Standard library only; read-only; binds to `127.0.0.1`.
- **`run --dashboard` / `resume --dashboard`** serve that dashboard from the run's own
  process while it executes and print its URL (`--dashboard-port`, default 8765; a free
  port is used if it is taken). It stops when the run ends.
- **Per-trial `prompts.json` and `sandbox_init.json`**, written just before the agent's
  first turn: the exact system and user prompts, and a size/mtime listing of the sandbox
  after the runtime's own setup. The dashboard shows the prompts, and a sandbox
  browser marks files as added, modified or deleted relative to that listing.
- **`plan.json`** in each run directory: the full trial list in execution order,
  written before the first trial. `resume` backfills it for older runs.
- **`status.json`** in each run directory: run state (`running`, `finished`,
  `aborted`, `failed`) plus a heartbeat every 10 s, so a killed run can be told
  apart from a slow one. Nothing that runs or grades trials reads either file, and
  `export` leaves both out.

### Changed

- **The integrity scan runs as each trial finishes**, not only when the run finalizes. A
  trial that reached the answer key is quarantined as its row is recorded, so a systematic
  leak (e.g. an arm whose sandbox does not confine it) is visible after its first trial.
  The run is not stopped. Finalize still re-scans every trial with the same rule.
- **File bodies no longer trip the scan on bare words.** The text of a file the agent
  writes or edits (`Write.content`, `Edit.old_string`/`new_string`) is matched only
  against path-shaped markers, so a variable named `ground_truth` is not a leak while a
  script opening `soln/truth.json` still is. Commands, paths and executed code are matched
  as before. Each hit now records `where` it matched (`input` or `file body`). Re-scanning
  the 596 transcripts in the hepbench-dev runs gives identical verdicts under both rules.

### Upgrading

No action needed. `--dashboard` is opt-in, and scores, reach, pass@k and pass^k are
unchanged. Runs recorded by 0.8.x open in `toolbench dashboard`: their plan is
re-enumerated from the manifest, and they show "no heartbeat" (or finished, once they have
a summary) since liveness, prompts and the initial sandbox were not recorded then.

## [0.8.2] — 2026-09-30

Token, cost and tool-adoption reporting. No API change and nothing touching
grading; reported token and cost figures change substantially.

### Fixed

- **`claude_code` token counts were ~10x low.** `_accumulate_usage` summed
  `usage.iterations`, which carries one entry whatever the turn count; the
  top-level `usage` block is the aggregate. On one task: input 76,947 reported
  against 730,550 actual, output 1,026 against 24,999. The error scaled with
  turn count, so it differed by arm.
- **No subscription run reported an API-equivalent cost.** A runtime's own figure
  reached `trial.json` but not `trials.jsonl`, so the cell aggregate read `None`.
  It now travels on `TrialResult` to the row; a rate-table estimate is a fallback
  that cannot overwrite it.
- **Domain-tool adoption was always zero for `claude_code`**, which suppressed
  the TOOLS section. Detection was `"__" in name`, and that runtime records calls
  unqualified. A domain tool is now one the arm served, read from
  `manifest["resolution"]` and matched per loadout on the unqualified name.
  Script-adoption hints derive from the served set instead of a hardcoded list.
- **`opening request` was the whole run on `codex`**, which emits one cumulative
  usage payload. The line is omitted unless the figure is strictly below the
  total.

### Changed

- **Rates come from `orchestral.llm.<provider>.pricing_model`**, retiring both
  tables in this repo. Covers dated snapshots and groq, and carries cache-write
  rates. An unknown model yields no rate record rather than `0.0`: the summary
  reads `no rates for '<model>'` and prints the token components regardless.
- **The COST block:**

  ```console
        cost      $0.00 charged (no metered spend)
        tokens    822,527 raw in  /  33,283 out          (per trial)
                       97 uncached  +  702,330 cache read  +  75,850 cache write
                  222,030 effective in          (uncached-equivalent)
                   75,858 opening request     (system prompt + tool schemas + task)
                  $0.3894 API-equivalent      $0.9456 without caching
  ```

  `effective in` is input re-expressed in uncached-equivalent tokens, solved from
  an authoritative cost where a runtime reports one. Cache reads bill ~0.1x base,
  writes ~1.25x (5m TTL) or ~2x (1h).
- **`tool_calls_by_name` is on the trial record**, so which tools an arm reached
  needs no transcript decompression.

### Upgrading

Token and cost figures are not comparable with 0.8.1 or earlier. `regrade` cannot
repair them — the counts were wrong when recorded and raw usage is not retained —
so a campaign whose token economics matter needs re-running. Scores, reach,
pass@k and pass^k are unaffected.

### Known approximation

Long-context pricing is applied when `initial_input` exceeds the threshold. That
field is the first request, so the test under-applies rather than over-applies;
treat a figure near a threshold as a lower bound.

## [0.8.1] — 2026-09-24

### Fixed

- **A model that finishes the task and gets it wrong is no longer labelled as
  having stopped early.** `MODEL_STOPPED_EARLY` was applied whenever the agent
  loop exited on a response carrying no tool calls and the rubric was
  incomplete. "The model thought it was done" is equally true of an agent that
  quit mid-execution and one that produced the whole deliverable and got the
  answer wrong, and only the first is stopping early — so the condition fired on
  both, and since a complete, confident, wrong answer is the most common outcome
  in a capability benchmark, in practice it relabelled nearly everything.

  The override replaced the judge's `INCOMPLETE_AT_<stage>` with a
  process-failure name, discarding which rung the trial reached, and it silenced
  the reason as well: the footer prints stage evidence for `INCOMPLETE_AT_X` but
  `judge_notes` for this mode, and `judge_notes` is empty on a clean stop. A
  three-trial symbolic run reported `MODEL_STOPPED_EARLY 3` and not one word
  about why, while the judge had correctly identified a *different* failed rung
  for each trial.

  The guard is `not any(grade.stages.values())` — any passed stage means the
  trial produced gradeable work and keeps its rung. `any` rather than "did the
  first stage pass", because a non-gating rubric of independent tolerance rungs
  gives its first stage no special standing. An agent that quits mid-execution
  has written no deliverable, so its first stage fails, so no stage passes, and
  it still lands on `MODEL_STOPPED_EARLY`.

  This also ends a disagreement between run time and regrade: `failure_modes`
  already documents that regrade "may legitimately upgrade it to NONE /
  INCOMPLETE_AT_<id>", and it does, so the same artifacts were labelled one way
  when produced and another when re-judged. They now agree.

  **Scores are unaffected.** `MODEL_STOPPED_EARLY` is in neither
  `HARD_PROCESS_FAILURES` nor `EXCLUDED_FROM_METRICS`, so reach, pass@k and
  pass^k are identical either way. What changes is only which bucket a trial is
  reported in.

  **Failure-mode distributions are therefore NOT comparable across this
  boundary.** A campaign run on 0.8.0 and one on 0.8.1 will bucket identical
  model behaviour differently, so do not diff two runs' FAILURES blocks across
  the gap and read it as a change in the models. `toolbench regrade --run-id
  <id>` re-derives the labels for a finished run from its preserved artifacts
  and brings it onto the new convention without re-running any trials.

- **`toolbench.__version__` is derived from package metadata instead of
  hardcoded.** It sat at `"0.4.0"` through four minor releases. Nothing caught
  the drift because nothing reads it: the CLI and the run manifest call
  `importlib.metadata.version("toolbench")`, so the exported constant was dead
  code telling anything that did read it the wrong release. It now reads the
  same source the CLI does, falling back to `0.0.0+unknown` in a source tree
  that was never installed, which makes the two incapable of disagreeing.

## [0.8.0] — 2026-09-15

Everything since 0.6.0. `pyproject.toml` was bumped to 0.7.0 in "Scope a trial's
skills to its own sandbox", but that version was never tagged or published, so
this release carries its changes too.

The theme is the same throughout: **a trial should receive exactly the
configuration its arm declares, and the run should be able to prove what that
was.** Most of what follows is a hole in one half of that or the other.

### Added

- **A loadout can source a skill from toolbase.** `skills:` previously took
  `{name, file}` only, so a skill shipping with a toolkit could be reached only
  by hardcoding a path into someone else's checkout — which pins the wrong
  thing, since the path is stable while the version toolbase serves is not.

  ```yaml
  skills:
    - toolbase: heptapod__feynrules   # the name `tb activate` uses
    - name: distance_recipe           # unchanged
      file: ./skills/distance_recipe.md
  ```

  Resolution goes through `tb list --json` rather than toolbase internals: the
  answer folds in two-layer config resolution, bundle availability, the slot's
  install scope, the loadout's allow/blocklists and slug normalisation, and most
  of that machinery is private. Requires toolbase ≥ 0.16.0.

  Only the **serving, active** slot is used. `tb list --json` emits one entry per
  installed slot, so a toolkit with five versions installed yields five rows for
  one skill pointing at five copies; filtering by name alone takes an arbitrary
  one, in practice the highest version rather than the pinned one. The copies
  genuinely differ.

- **Loadouts can carry a `system_prompt_addendum`.** A domain harness is tools +
  skills + the framing that says the toolset exists and is the intended path.
  Only the first two were modelled, so a `tools_*` arm measured a bundle nobody
  would deploy. It lives on the loadout, never reaching a no-tools arm where it
  would describe tools that are not there.

- **The manifest records the ambient environment and the benchmark's own SHA.**
  A tools arm reaches into a pinned toolkit venv and that version was already
  recorded; a no-tools arm reaches into whatever the machine has, which is just
  as much part of the measured configuration because the control arm's
  capability rests on it entirely.

- **The runner records when an agent rewrites its own sandbox seed.** The seed is
  a contract: `bare` ships one file the rubric is written against, and nothing
  stopped an agent clobbering it and validating against its own substitute.

### Changed

- **Skills are delivered whole.** A directory-form skill keeps `references/` and
  `scripts/` beside its `SKILL.md` and the guide links to them; copying the
  markdown alone shipped an index of dangling links. Both delivery paths now
  bring the tree, and toolbase's `is_dir` distinguishes directory-form skills
  from flat single-file ones, which would break if copied as a tree.

- **Skills resolve where tools resolve**, inside `build_agent_tools`. That is
  what the CLI's pre-run resolution preview calls, so a skill that would not
  reach the agent now fails before any trial starts and the arm recorded under
  `manifest["resolution"]` describes both halves of the loadout rather than only
  its tools.

- **The trial record names what was resolved, not what was declared.**
  `"skills": ["feynrules"]` became a record carrying toolkit, slug, slot, path
  and form. The same skill differs between installed slots of one toolkit, and
  a bare name cannot say which supplied the guidance a run measured.

- **A declared skill that would not surface is now an error** — `not-enabled`,
  `gated` or `off` raises at resolution with the reason and its fix, matching
  how a missing `file:` was already treated. An arm thinner than the
  measurement claims fails silently in the results otherwise.

- **Codex delivers a guide in full via `AGENTS.md`, not as a pointer.** The
  pointer left "did the agent choose to open the file" inside the measurement,
  and on one run that nuisance variable dominated: six tools served and visible,
  the guide in the sandbox, neither touched in fifteen turns.

- **The prompt pointer carries the skill's description.** Runtimes with a native
  skill concept surface name and description themselves; runtimes without one
  got `- skills/<slug>.md: <slug>`, the slug twice, saying nothing about when
  the file matters.

- **Paired condition deltas are computed from the graded score**, not from
  binary stages. The headline ablation number was structurally incapable of
  reporting an effect.

- (breaking, internal) `prepare_skills` returns `(addendum, records)` rather
  than the addendum alone.

### Fixed

- **Ambient user settings no longer leak into a trial.** The `claude_code`
  runtime drives the real CLI, which loaded the machine's own settings and every
  guide in `~/.claude/skills/` into every arm of every run — including a
  `core_only` arm defined not to have them, with nothing in the manifest
  recording it.

- **Trial sandboxes no longer inherit the benchmark repo's project skills.**
  Sandboxes live inside the repo, so the CLI resolved project scope from the
  enclosing root and every trial inherited `.claude/skills/` — in one case a
  guide describing the benchmark system and where `ground_truth/` lives.

- **A trial's Bash cannot read the repo's git object store.** Deny-reading the
  benchmark directory does not protect the answer key: git keeps a second copy
  of every tracked file in `.git/objects`, and `git show HEAD:<path>` reads it
  without touching the working tree.


## [0.6.0] — 2026-08-03

### Changed (breaking)

- **A `toolbase:` source names a `loadout:`, not a `profile:`.** toolbase renamed profiles to loadouts in its 0.12 and removed the old spellings outright, so every call toolbench made into it raised. Both tool-resolution paths were dead: the in-process orchestral bridge (`toolbase_tools(profile=...)` → `TypeError`) and the MCP subprocess the `claude_code` / `codex` runtimes spawn (`toolbase serve --profile` → `No such option`). Any benchmark with a `toolbase:` source could not resolve its tools at all.

  ```yaml
  sources:
    - toolbase: { loadout: default }    # was: { profile: default }
  ```

  The runtime kwarg and attribute are `loadout` too — toolbase adopted this word *because* it was already toolbench's, so a `toolbase_`-prefixed variant would reintroduce the translation the rename removed.

  No alias: `profile:` raises and names its replacement. Silence would be worse here than usual — a benchmark whose tools fail to resolve doesn't error, it runs as a *tool-less arm* and grades as a valid condition, so a stale config would quietly turn a comparison into a measurement of the model alone.

  Requires `toolbase>=0.12`; the extra was pinned at `>=0.3.0`, which no longer describes anything that works.

### Fixed

- **The toolbase tests validated toolbench against a toolbase that no longer existed.** They run against a fake module injected into `sys.modules`, because toolbase is an optional dependency and the suite has to pass without it. The fake declared the signature toolbench *believed* toolbase had, so when toolbase changed, the two drifted together and the suite stayed green over a completely broken integration — which is how the breakage above went unnoticed through a release.

  The fake now tracks the real signature, and a new contract test asserts against the installed toolbase directly — kwargs the resolver passes by name, flags the CLI runtimes put in argv, and the discovery attributes provenance reads. It skips when toolbase isn't installed, so the no-toolbase path is unchanged. Verified by simulating a regressed toolbase: the contract tests fail, where before nothing did.

- **Setup instructions used a flag that no longer exists.** The toolbase guide told you to run `tb install -e examples/calculator -g -a`; `-g` was removed in toolbase 0.12 in favour of `-u`, and `-a` now activates the *project* rather than the user-level loadout. Both the guide and the manual said otherwise.

## [0.5.0] — 2026-07-28

### Fixed

- **Subscription runs no longer book spend they never incurred.** The `claude`
  CLI prints `total_cost_usd` on every run — an API-equivalent figure, not money
  drawn — and the runner fed it straight into the budget tracker. A five-trial
  haiku cell therefore reported $1.29/trial and an opus cell $5.31/trial against
  caps that nothing was drawing down, and a long enough run could abort on a
  budget it was not consuming. Codex only ever looked correct because its CLI
  emits no cost field at all, so the gap stayed invisible until a claude-code and
  a codex run were compared in the same campaign.

  A harness declaring `provider.name: subscription` now zeroes the trajectory
  cost before the budget sees it and preserves the CLI figure as
  `estimated_api_equivalent_cost_usd` on the trial record, alongside the
  token-based estimate the summary already computed for runtimes reporting no
  cost. Metered API harnesses are unaffected.

### Changed

- **The summary states the billing mode outright** rather than leaving it
  inferable from a `$0.00` spend: `$0.00 spent — SUBSCRIPTION (no metered API
  spend)`, plus the API-equivalent when known. A subscription run and a run that
  happened to cost nothing are different claims, and only one of them is
  reproducible from a budget cap. `summary["subscription_harnesses"]` records
  which harnesses ran unmetered.

- **`--models` / `--model` is now optional** when every selected harness pins its
  own `provider.model`. A campaign defining one harness per (runtime × model)
  puts the model in the manifest as configuration; requiring the flag again asks
  for the same fact twice and invites the two disagreeing — the flag silently
  won, so a harness named for one model could run another. When omitted the model
  is taken from the harness and echoed as `models: <id> (from harness
  provider.model)`. Selecting several harnesses that pin *different* models
  without `--models` is an error rather than a cross product, since sweeping the
  harness and model axes together is the opposite of what a per-model harness
  means. Passing `--models` explicitly sweeps exactly as before.

### Upgrade note

`--max-cost-usd` no longer bounds a run on a subscription harness, because there
is no metered spend to cap. The flag is still required and still bounds metered
harnesses; on subscription harnesses, wall-clock and trial count are the real
limits.

## [0.4.0] — 2026-07-28

### Added

- **`toolbench export`** — turn a completed run into something you can share.
  A run directory is a working artifact: gigabytes of transcripts and
  intermediate data carrying absolute paths from the machine that produced it,
  which is not a thing you can attach to a paper or render a results page from.
  `export` writes two layers instead:

  - `trials.jsonl` — one flat, denormalized, **schema-versioned** row per trial
    (cell coordinates, score, pass/fail against the rubric's own threshold,
    per-stage credits/weights/metrics, telemetry, provenance). Kilobytes.
    Denormalized on purpose so a consumer needs no join logic and no knowledge
    of toolbench's internal layout.
  - `bundle/` — the graded evidence behind those rows: per-trial answer files,
    audit logs, run summaries, manifest. Megabytes.

  Transcripts are excluded by default (`--include-transcripts` opts in): they
  dominate the size and, being binary, are copied verbatim rather than scrubbed.
  Machine-specific absolute paths are rewritten to `${HOME}` / `${RUN}`
  placeholders unless `--no-scrub` is passed. `--archive` also writes a
  `.tar.gz`. On a representative 5-trial run this is 2.7 GB -> 13 MB (1.8 MB
  compressed).

  `schema_version` is the compatibility contract: additive changes bump the
  minor, anything that moves or retypes an existing field bumps the major.

## [0.3.0] — 2026-07-24

### Added

- **MCP preflight verification.** Before any trial runs (and in `--dry-run`), a
  run now verifies that every MCP-serving harness × tools-loadout can actually
  reach its tools: it starts the loadout's `toolbase serve --profile …` exactly
  as the CLI runtime would and completes an MCP `initialize` + `tools/list`
  handshake. If the profile serves zero tools, the handshake times out, or the
  resolved tools are missing, the run **aborts with exit 2 before executing a
  single trial** and prints which cell failed. Previously a `tools` loadout that
  could not reach its tools ran the entire arm silently tool-less and still
  graded as a valid tools result. Verification is gated to the runtimes that
  serve toolbase over MCP (`claude_code`, `codex`) via
  `runtime_serves_toolbase_mcp`; in-process runtimes (orchestral) resolve tools
  directly and are unaffected. New helpers: `verify_toolbase_mcp`,
  `runtime_serves_toolbase_mcp`.

### Fixed

- **`_toolbase_command()` now fails loudly.** When the `toolbase` executable
  cannot be located (neither on `PATH` nor beside the running Python), it raises
  with an actionable message instead of returning a bare `"toolbase"`. The bare
  fallback silently produced a broken `.mcp.json` whose stdio server failed to
  launch (`command not found` on the child's `PATH`), leaving the agent with
  "No such tool available" while the trial still graded as if tools were
  present — a failure mode that surfaced when an env's `toolbase` install was
  in flux. Combined with the preflight above, an unresolvable toolbase is now
  caught before the benchmark begins.

## [0.2.1] — 2026-07-24

Runtime and metrics hardening surfaced by the first publication benchmarking campaign.

### Added

- **`SESSION_LIMIT` failure mode.** A subscription coding-agent CLI (`claude-code` / `codex`) that refuses a request because the logged-in account hit its plan's session/usage quota is no longer misfiled as an `AGENT_CRASH` scored 0. It is classified as a distinct `SESSION_LIMIT` mode (detected from the CLI limit text, checked before `RATE_LIMITED` so the API's `insufficient_quota` still maps to `RATE_LIMITED`), dropped from the scored population (reach / pass@k / stage funnel / paired deltas) via `EXCLUDED_FROM_METRICS`, and re-run on `resume`. The runner aborts the remaining queue on the first one — every later trial would fail identically until the quota resets — and reports the abort reason. Excluded rows stay on disk and surface as per-cell and run-level excluded counts. ([#23](https://github.com/tonymenzo/toolbench/pull/23))
- `gpt-5.6-sol` subscription API-equivalent pricing entry for cost estimation.

### Changed

- **Benchmark agents can no longer read Toolbase toolkit sources off disk.** A trial's `protected_paths` now also deny the agent read access to editable toolkit checkouts (`source_path` in each cached toolkit's `.install_meta.yaml`) and toolkit runtime data directories (`base_directory` in toolkit configs). Without this, an agent in a `core_only` control arm could bypass the MCP interface and import the real tool implementations straight off the filesystem, contaminating the control. MCP server children are not confined by the agent's shell filesystem profile, so declared Toolbase loadouts still execute normally.

### Fixed

- **`claude-code` runtime ignored the `--models` sweep** — every cell ran the harness provider's default model instead of the requested one, so a model axis silently collapsed to a single model. The runtime now honors the swept model.
- **Toolbase MCP command resolution.** Child MCP processes launched a bare `toolbase` command, which failed when Toolbench was started with an absolute virtualenv Python whose `bin/` was not on `PATH`. The command is now resolved to an absolute path (`PATH` → the executable beside the running Python → bare command as a last-resort fallback so the CLI can report a normal MCP startup error).

## [0.2.0] — 2026-06-05

- Continuous / non-gating scoring, `codex` and `claude-code` subscription runtimes, selectable LLM judge, trajectory integrity auditor, subscription cost estimation, and parallel-run hardening.

---

Versions before 0.2.0 predate this changelog; see the git history and release commit subjects for their contents.
