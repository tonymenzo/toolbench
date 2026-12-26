# Evals

A **benchmark** is graded: its rubric is a list of checks and a trial gets a score.
That needs an answer you can check mechanically, and enough trials for the score to
mean something.

An **eval** is reviewed: it names the quantities a complete answer contains and the
questions a reviewer answers about the run, and a trial gets a written review. One
trial per change is the ordinary case. Use an eval when the question is "did this
change to the tools make the run better, and what is still missing?" and a rubric
would be stricter than what you know about the answer.

The two share everything else: variants, prompts, the runner, the trial records. An
eval becomes a benchmark by giving it a rubric.

## Declare one

`benchmark.yaml`:

```yaml
name: scalar-width
version: "1"
kind: eval
default_variant: standard

expectations:
  quantities:
    - id: width
      description: Total width of the scalar at the mass asked for
      unit: GeV
      context:                  # optional
        value: 4.1e-3
        source: "arXiv:1234.56789, Table 2"
    - id: lifetime
      description: Proper lifetime

review:                         # optional; these three are the default
  axes:
    - id: tools_used
      question: Do the results come from tool calls?
    - id: order_of_magnitude
      question: Is each expected quantity reported, within a factor of ten of its context value?
    - id: workflow
      question: Is the chain of steps the one the task calls for, with its checks run?
```

- `kind: eval` makes `rubric:` optional. An eval that has one is graded as well as reviewed.
- A quantity's `context` is there so a reviewer can tell an answer of the right order from
  one that is not. A value needs its `source`. It is not an answer key: nothing grades
  against it, and a review records the ratio without turning it into a score.
- `expectations` and `review` stay in the benchmark directory. Only the variant's seed is
  copied into a trial's workspace, and the prompts are the variant's.

Variants are declared as for a benchmark (`variants/<name>/variant.yaml` with its prompts).
`examples/eval_minimal` is a complete one.

## Run a trial

An eval without a rubric has nothing for `toolbench run` to score, so it runs through
`toolbench external` ([external workflows](../external-runs.md)):

```sh
toolbench external prepare path/to/eval runs/iteration-1
toolbench external hylo runs/iteration-1 --config hylo.yaml --timeout 3600
```

or, for a workflow run by hand in `runs/iteration-1/workspace`:

```sh
toolbench external evaluate runs/iteration-1 --execution-status completed
```

Either way the run ends with its execution status and artifacts recorded, and no grade.

## Review it

```sh
toolbench external review runs/iteration-1 --template > review.json
# fill review.json: read trial.json, transcript.jsonl.gz and the workspace
toolbench external review runs/iteration-1 --file review.json
```

The template carries the eval's axes and quantities and the run's facts (status, agents,
tool calls by name, cost). A review gives:

| Field | Content |
| --- | --- |
| `reviewer` | `name`, and `kind`: `agent` or `person` |
| `axes` | for every axis, a `verdict` (`pass`, `partly`, `fail`) and its `justification` |
| `quantities` | for every expected quantity, its `value`, `unit` and `where` in the run it is given; or `{"reported": false, "note": ...}` |
| `gaps` | steps no tool covered: `step`, `done_instead`, optional `proposed_tool`, `severity` |
| `defects` | tool faults met: `tool`, `description`, optional `call_id`, `severity` |
| `withheld_result_used` | whether the run used a result it was not meant to have (`used`, `note`) |
| `summary` | a few sentences |

`severity` is `blocking`, `major` or `minor`.

The review is checked against the eval before it is stored, and every fault is reported
at once: an axis left out or not of this eval, a verdict without a justification, a
quantity not addressed, a value that is not a number, a value without where it comes
from. A run is reviewed only once it has ended, only while its benchmark files and seeded
inputs are unchanged, and not by an agent that took part in it.

For a quantity with a context value in the same unit, the stored review adds `ratio`,
`log10_ratio` and `within_factor_ten`. There is no overall score.

Every review is kept in `reviews/<id>.json`; `external-review.json` is the latest. A
benchmark's run can be reviewed too, on the default axes.

## Compare iterations

```sh
toolbench external compare runs/iteration-1 runs/iteration-2 runs/iteration-3
toolbench external compare --under runs        # every run in the directory, in order of start
```

For each run: execution, model, agents, tool calls, cost, the toolkits it was served
(for a linked source checkout, the commit it was at, with `+` when it had uncommitted
changes), the rule grade if any, and the review. Between consecutive runs: toolkits that
moved, verdicts that changed and in which direction, quantities that appeared or moved,
tools used for the first time or no longer, and the change in gaps and defects.

```
[1] iteration-1   scalar-width 1 [standard]   task 3f9c2a1b7d04
    execution  completed, 41.0 min, model-a, 1 agent(s), 37 tool calls (2 errors), $6.10
    toolkits   my-toolkit editable-dev @a41c09e2
    review     tools_used fail, order_of_magnitude partly, workflow partly   (by reviewer-1)
      width: 0.0081 GeV, 1.98 x context
      lifetime: not reported
      gaps 1 blocking, 1 major, 0 minor; defects 0 blocking, 0 major, 1 minor

[1] -> [2]
    toolkit my-toolkit: editable-dev @a41c09e2 -> editable-dev @7be2d310
    tools_used: fail -> pass (better)
    lifetime: now reported
    tools first used: WidthTool
    gaps: blocking -1
```

Runs are compared only when they are trials of the same task: `task_sha256` in
`external-run.json`, one digest of the benchmark's files, its declared dependencies, the
variant and the prompts. Editing the prompt or the expectations between iterations
changes it, and `compare` refuses, because the difference would then not be a difference
in the system under test. `--allow-drift` compares anyway and marks the result.

`--json` prints the same comparison as data.

No statistics are computed. Several runs of one version are listed one by one; for
paired statistics over many trials, give the task a rubric and use `toolbench run`.

## One eval, successive versions of a toolkit

The eval states the task; what is under test is given when the trial is started:

```sh
toolbench external prepare path/to/eval runs/dev-2
toolbench external hylo runs/dev-2 --config hylo.yaml --timeout 3600 \
    --toolbase-profile candidate-dev-2.yaml --max-cost-usd 20
```

`candidate-dev-2.yaml` is a Toolbase loadout file with its `versions:` pins. The task
digest does not depend on it, so the runs compare, and each run records the versions and
source revisions it was served. A variant with no system prompt leaves the root's prompt
to `hylo.yaml`, which is how a system is tested with the prompt it already has.

## As tools for an agent

`toolkit/` is a Toolbase toolkit that offers all of this as tools (`DefineEval`,
`StartTrial`, `ReadTrial`, `SubmitReview`, `CompareTrials` and others) in four bundles,
`define`, `run`, `read` and `judge`, with a skill on how to use them. See
`toolkit/README.md`.

## From Python

```python
from toolbench import review, compare

doc = review.template(run_dir)["review"]
...                                   # fill it
record = review.submit(run_dir, doc)  # raises review.ReviewError(problems=[...])

result = compare.compare(compare.runs_under("runs"))
print(compare.render(result))
```
