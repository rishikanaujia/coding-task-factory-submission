# Submission: six tasks from pallets/click

Innodata AI Hackathon, Track 1 (Coding Task Factory). Every task starts from
pallets/click 8.5.1 at commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`,
where all of click's existing tests pass. Licence: BSD-3-Clause.

## Results

Graded by Harbor 0.25 with the hackathon's commands
(`harbor run -p <task> -a nop|oracle -k 1 -o <out> --no-delete -y`).

| Task | Type, size | Area | nop | oracle | New tests | Existing tests broken |
|---|---|---|---|---|---|---|
| 001 Add preserve_paragraphs parameter to style function | feature, small | `termui.py` | 0.0 | 1.0 | 9 | 0 of 2,434 |
| 002 Add optional multiple argument support to Tuple type | behaviour change, small | `types.py` | 0.0 | 1.0 | 7 | 0 of 2,435 |
| 003 Add hidden parameter to Argument class | feature, small | `core.py` | 0.0 | 1.0 | 6 | 0 of 2,434 |
| 004 Support case_insensitive matching in Path type | feature, small | `types.py` | 0.0 | 1.0 | 11 | 0 of 2,435 |
| 005 Add show_default_on_error parameter to Option | behaviour change, small | `core.py` | 0.0 | 1.0 | 4 | 0 of 2,435 |
| 006 Add custom error message formatting to Choice type | feature, medium | `types.py` | 0.0 | 1.0 | 9 | 0 of 2,434 |

The existing-test count is the length of each task's `tests/pass_to_pass.json`.
None of the six features exists in click's upstream `main` (checked at
`08b803c`, 16 November 2026).

`harbor/` was exported again on 5 December 2026 with this repository's `main`
at `dd5e390`, after the last code changes before submission: the files and
their permissions are identical, so the results above apply to the code as
submitted.

## What is here

| Folder | What it is |
|---|---|
| `generated/` | The run exactly as the pipeline wrote it: `report.md`, `report.json` and one package per accepted task, with its `evidence.json`. 6 requested, 9 proposed, 6 accepted, 0 rejected, in 460 s. |
| `tasks/` | The final packages: the generated ones, re-validated, with the two manual fixes below. |
| `harbor/` | The final packages as Harbor 0.25 tasks, written by `task-factory harbor`. **These are the tasks to grade.** |
| `harbor-results/` | Harbor's own output for the nop and oracle runs of every task: the console log, `result.json`, and the verifier's `results.json`, `reward.txt` and test output. |

In the copied Harbor output, absolute paths on the machine that ran it were
shortened to paths relative to the repository. Nothing else was changed.

## Manual fixes, and what was re-checked

Two tasks were edited by hand after the run. Each edited package says so in its
`evidence.json` (`"provenance": {"origin": "edit", "based_on": 1}`) and went
through the six hard checks again before it was kept.

- **003, hidden Argument.** The requirement now says what a hidden argument
  does to the usage line and to a help page that mixes hidden and visible
  arguments. The patch was changed to match: a `hidden` parameter on
  `Argument`, and `format_arguments` skips hidden arguments. One test was added.
  35 lines changed.
- **005, show_default_on_error.** The generated title ("Add optional default
  value display customization to Option") did not describe the change. The
  task was renamed; the requirement, patch and tests are unchanged.

After the run, the test image gained `less`, the pager click's
`echo_via_pager` tests call. That turned click's 24 failing tests at baseline
into passing ones: 2,434 reliably passing, 0 failing, 0 flaky. All six
packages were re-validated against that baseline. The blind-solve result, the
models and the attempt counts come from the original run, as recorded, because
re-running them needs the models.

## Reproduce

From the repository root, with Python 3.12 or later, [uv](https://docs.astral.sh/uv/)
and Docker running:

```bash
uv sync

# Re-run the six checks on a package; needs no model
uv run task-factory validate submission/click-cf19179/tasks/003-add-hidden-parameter-to-argument-class

# Write the packages as Harbor tasks; needs no model and no Docker
uv run task-factory harbor submission/click-cf19179 --license BSD-3-Clause --out /tmp/click-harbor

# Grade one with Harbor 0.25
pip install "harbor==0.25.*"
harbor run -p submission/click-cf19179/harbor/003-add-hidden-parameter-to-argument-class \
  -a oracle -k 1 -o /tmp/harbor-out --no-delete -y
```

To generate a new set (needs the models in `.env`, see `.env.example`):

```bash
uv run task-factory run https://github.com/pallets/click.git \
  --commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
  --tasks 6 --types feature,behaviour_change
```

A new run proposes different tasks: the models do not give the same answer twice.

## Models

- Task designer: `claude-haiku-4-5`
- Task author and blind solver: `claude-sonnet-5-5`

Both are reached through an OpenAI-compatible endpoint, configured in `.env`.
Each task's `evidence.json` records the models that worked on it.
