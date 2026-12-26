# toolbench (toolkit)

Toolbench as tools an agent can call: define an eval, run trials of it, read what
each trial did, review it, and compare trials across versions of what is under test.

```sh
tb install -e /path/to/toolbench/toolkit      # from a checkout
```

| Bundle | Tools | For |
| --- | --- | --- |
| `define` | `DefineEval`, `CheckEval` | whoever states the task and what a complete answer contains |
| `run` | `StartTrial`, `TrialStatus`, `StopTrial`, `ListTrials` | whoever runs trials |
| `read` | `ReadTrial`, `TrialStatus`, `ListTrials` | anyone who needs to see what a trial did |
| `judge` | `ReviewTemplate`, `SubmitReview`, `GradeTrial`, `CheckEval`, `CompareTrials` | the reviewer |

`CompareTrials` is in `define` and `judge`: it shows what the reviews found, including each
quantity's ratio to its context value, from which the expectations can be worked out. `run`
and `read` show neither the expectations nor a judgement.

The bundles exist so that roles can be kept apart by what each agent is granted. An agent
that builds what is under test should hold neither `define` nor `judge`: it would
otherwise write the test it is measured by, or see the expectations.

Every path is resolved inside `base_directory`. A trial is a Toolbench external run
(`toolbench external hylo`) started as a separate process; its run directory holds
`external-run.json`, `trial.json`, `transcript.jsonl.gz`, the workspace and the reviews.
See the `running_evals` skill and Toolbench's `userdocs/guides/evals.md`.

Limits: a trial's separation from the eval's expectations is one of inputs (they are
never copied into its workspace), not an operating-system boundary. Confine the trial
agent's file access in its own configuration.
