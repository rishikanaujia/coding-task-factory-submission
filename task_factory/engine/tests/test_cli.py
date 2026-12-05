"""Tests for the `task-factory` command, using the local runner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from task_factory.engine import cli, gitutil

# Every test here runs the command line, so every one is isolated from the
# developer's folder, environment and .env (see `isolated_cli`).
pytestmark = pytest.mark.usefixtures("isolated_cli")


def test_baseline_prints_a_summary_and_exits_zero(shop_repo: Path, capsys):
    """The plain case: a repository whose tests pass."""
    code = cli.main(["baseline", str(shop_repo), "--runner", "local"])

    out = capsys.readouterr().out
    assert code == 0
    assert gitutil.head_commit(shop_repo)[:12] in out
    assert "2  reliably passing" in out
    assert "0  failing already" in out
    assert "0  flaky" in out
    assert "python -m pytest, run 2 times" in out


def test_baseline_lists_tests_that_already_fail(make_repo, capsys):
    """Ignored tests are named, so a person can see what is being set aside."""
    repo = make_repo(
        {
            "test_mixed.py": (
                "def test_ok():\n    assert True\n\n"
                "def test_broken():\n    assert False\n"
            )
        }
    )

    code = cli.main(["baseline", str(repo), "--runner", "local"])

    out = capsys.readouterr().out
    assert code == 0
    assert "1  failing already" in out
    assert "Failing:\n  test_mixed::test_broken" in out


def test_baseline_json_output_is_machine_readable(shop_repo: Path, capsys):
    """`--json` prints the whole environment record and nothing else on stdout."""
    code = cli.main(["baseline", str(shop_repo), "--runner", "local", "--json"])

    record = json.loads(capsys.readouterr().out)
    assert code == 0
    assert record["commit"] == gitutil.head_commit(shop_repo)
    assert record["runner"] == "local"
    assert len(record["baseline"]["stable_passing"]) == 2


def test_options_override_settings(shop_repo: Path, capsys):
    """`--runs` and `--test-cmd` reach the engine."""
    code = cli.main(
        [
            "baseline", str(shop_repo), "--runner", "local",
            "--runs", "3", "--test-cmd", "python -m pytest tests",
        ]
    )  # fmt: skip

    assert code == 0
    assert "python -m pytest tests, run 3 times" in capsys.readouterr().out


def test_a_repository_whose_tests_all_fail_exits_one_with_a_message(make_repo, capsys):
    """An expected failure is reported in a sentence on stderr, with exit code 1
    and no traceback.
    """
    repo = make_repo({"test_bad.py": "def test_bad():\n    assert 1 == 2\n"})

    code = cli.main(["baseline", str(repo), "--runner", "local"])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.startswith("error: ")
    assert "no reliably passing test" in captured.err
    assert "Traceback" not in captured.err


def test_a_path_that_is_not_a_repository_exits_one(tmp_path: Path, capsys):
    """A wrong path is a user mistake, not a crash."""
    code = cli.main(["baseline", str(tmp_path / "nowhere"), "--runner", "local"])

    assert code == 1
    assert capsys.readouterr().err.startswith("error: ")


def test_scratch_folders_are_removed_afterwards(shop_repo: Path):
    """Checkouts and working copies are temporary; a run must not leave them."""
    cli.main(["baseline", str(shop_repo), "--runner", "local"])

    work = Path(".factory") / "work"
    assert work.is_dir()
    assert list(work.iterdir()) == []


# --- task-factory models -----------------------------------------------------


def _checks(ok: bool) -> list:
    from task_factory.engine.llm.check import ModelCheck

    info = {
        "endpoint": "https://gateway.example.com/v1",
        "model": "test-model",
        "structured_output": "json_schema",
    }
    return [
        ModelCheck(role="REASONING", ok=True, seconds=1.0, info=info),
        ModelCheck(
            role="NON_REASONING",
            ok=ok,
            seconds=0.5 if ok else 0.0,
            info=info if ok else {},
            error=""
            if ok
            else "model settings are incomplete; set NON_REASONING_MODEL",
        ),
    ]


def test_models_reports_each_role_and_exits_zero_when_all_answer(monkeypatch, capsys):
    """The plain case: both roles usable."""
    monkeypatch.setattr(cli, "check_models", lambda: _checks(ok=True))

    code = cli.main(["models"])

    out = capsys.readouterr().out
    assert code == 0
    assert "REASONING: ok" in out
    assert "NON_REASONING: ok" in out
    assert "model:    test-model" in out


def test_models_exits_one_and_says_why_when_a_role_fails(monkeypatch, capsys):
    """A failing role is shown with its error, and the exit code says so."""
    monkeypatch.setattr(cli, "check_models", lambda: _checks(ok=False))

    code = cli.main(["models"])

    out = capsys.readouterr().out
    assert code == 1
    assert "NON_REASONING: FAILED" in out
    assert "NON_REASONING_MODEL" in out


def test_models_json_output_never_contains_a_key(monkeypatch, capsys):
    """The result may be pasted into an issue or a log."""
    monkeypatch.setattr(cli, "check_models", lambda: _checks(ok=True))

    cli.main(["models", "--json"])

    out = capsys.readouterr().out
    assert json.loads(out)[0]["role"] == "REASONING"
    assert "api_key" not in out


# --- task-factory run --------------------------------------------------------


@pytest.fixture
def scripted_agents(monkeypatch, discount_spec, make_impl, solver_answers):
    """Replace the designer, author and solver with scripted models."""
    from task_factory.engine.llm import FakeLLM
    from task_factory.engine.models import TaskSpecList

    def install(author_answers: list, solver: list | None = None) -> dict:
        agents = {
            "designer": FakeLLM([TaskSpecList(tasks=[discount_spec])]),
            "author": FakeLLM(author_answers),
            "solver": FakeLLM(solver_answers() if solver is None else solver),
        }
        monkeypatch.setattr(cli, "client_for_agent", lambda name: agents[name])
        return agents

    return install


def test_run_reports_an_accepted_task_with_its_checks(
    shop_repo: Path, scripted_agents, make_impl, capsys
):
    """The plain case: one task proposed, authored and accepted."""
    scripted_agents([make_impl()])

    code = cli.main(["run", str(shop_repo), "--runner", "local", "--tasks", "1"])

    out = capsys.readouterr().out
    assert code == 0
    assert "attempted 1; accepted 1." in out
    assert "ACCEPTED  Add percentage discounts" in out
    assert "[pass] new_tests_fail_without_patch" in out
    assert "author: scripted, 1 requests" in out
    (run_dir,) = Path("runs").iterdir()
    assert f"Report:   {run_dir / 'report.md'}" in out
    assert f"Packages: {run_dir / 'tasks'} (1)" in out
    assert (run_dir / "tasks" / "001-add-percentage-discounts" / "task.toml").exists()


def test_run_exits_one_when_nothing_was_accepted(
    shop_repo: Path, scripted_agents, make_impl, capsys
):
    """A script depending on tasks must be able to tell that none came out."""
    toothless = (
        "from shop.cart import total\n\n\n"
        "def test_total_again():\n    assert total([5]) == 5\n"
    )
    scripted_agents([make_impl(tests=toothless)])

    code = cli.main(
        [
            "run",
            str(shop_repo),
            "--runner",
            "local",
            "--tasks",
            "1",
            "--max-repairs",
            "0",
        ]
    )

    out = capsys.readouterr().out
    assert code == 1
    assert "REJECTED  Add percentage discounts" in out
    assert "[FAIL] new_tests_fail_without_patch" in out
    assert "reason: No new test fails on the original code" in out


def test_run_stops_before_any_work_when_model_settings_are_missing(
    shop_repo: Path, capsys
):
    """No container is built and no repository cloned for a run that cannot
    reach a model.
    """
    code = cli.main(["run", str(shop_repo), "--runner", "local"])

    assert code == 1
    assert "model settings are incomplete" in capsys.readouterr().err
    assert not (Path(".factory") / "work").exists()


def test_only_the_env_file_in_the_current_folder_is_loaded(
    shop_repo: Path, monkeypatch, capsys
):
    """A .env is read from where the command is run, never found by searching
    upwards from the source tree. Otherwise a test, or a user in another folder,
    could silently pick up real model settings.
    """
    loaded = []
    monkeypatch.setattr(cli, "load_dotenv", lambda path=None, **kw: loaded.append(path))

    cli.main(["baseline", str(shop_repo), "--runner", "local"])

    assert loaded == [Path.cwd() / ".env"]


def test_run_json_prints_the_report_and_out_chooses_the_folder(
    shop_repo: Path, scripted_agents, make_impl, tmp_path: Path, capsys
):
    """`--json` prints exactly what was written as report.json, and `--out`
    says where runs go.
    """
    scripted_agents([make_impl()])
    out_dir = tmp_path / "elsewhere"

    code = cli.main(
        ["run", str(shop_repo), "--runner", "local", "--tasks", "1", "--json"]
        + ["--out", str(out_dir)]
    )

    printed = capsys.readouterr().out
    (run_dir,) = out_dir.iterdir()
    assert code == 0
    assert printed == (run_dir / "report.json").read_text()
    assert json.loads(printed)["counts"]["accepted"] == 1
    assert not Path("runs").exists()


def test_a_run_that_fails_before_producing_anything_leaves_no_run_folder(
    make_repo, scripted_agents, capsys
):
    """Stage 1 failed, so there is nothing to report on; an empty folder per
    failed start would only be clutter.
    """
    scripted_agents([])
    repo = make_repo({"test_bad.py": "def test_bad():\n    assert False\n"})

    code = cli.main(["run", str(repo), "--runner", "local"])

    assert code == 1
    assert list(Path("runs").iterdir()) == []


def test_run_shows_soft_checks_as_advisory_and_counts_the_solver(
    shop_repo: Path, scripted_agents, make_impl, capsys
):
    """The soft checks appear, marked so that one not passing is not read as a
    failed task, and the solver's requests are reported separately.
    """
    wrong = {
        "path": "src/shop/cart.py",
        "old_text": "    return sum(prices)\n",
        "new_text": (
            "    return sum(prices)\n\n\ndef apply_discount(a, p):\n    return a\n"
        ),
    }
    from task_factory.engine.models import FileRequest, Solution

    scripted_agents(
        [make_impl()],
        solver=[
            FileRequest(paths=["src/shop/cart.py"]),
            Solution.model_validate({"edits": [wrong]}),
        ],
    )

    code = cli.main(["run", str(shop_repo), "--runner", "local", "--tasks", "1"])

    out = capsys.readouterr().out
    assert code == 0
    assert "ACCEPTED  Add percentage discounts" in out
    assert "[advisory: pass] partial_patch" in out
    assert "[advisory: not passed] blind_solve" in out
    assert "solver: scripted, 2 requests" in out


def test_no_soft_checks_skips_both_and_builds_no_solver(
    shop_repo: Path, scripted_agents, make_impl, capsys
):
    """`--no-soft-checks` saves the model requests and the test runs."""
    agents = scripted_agents([make_impl()])

    code = cli.main(
        ["run", str(shop_repo), "--runner", "local", "--tasks", "1", "--no-soft-checks"]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "advisory" not in out
    assert "solver:" not in out
    assert agents["solver"].requests == []
    assert out.count("[pass]") == 6


# --- task-factory run --types --sizes (ENG-53) ---------------------------------


def test_run_limits_types_and_sizes_and_the_report_records_them(
    shop_repo: Path, scripted_agents, make_impl, capsys
):
    """The designer is told the limits; a proposal inside them is kept; the
    report says what the run was limited to, in the enums' order whatever
    order they were given in.
    """
    agents = scripted_agents([make_impl()])

    code = cli.main(
        [
            "run",
            str(shop_repo),
            "--runner",
            "local",
            "--tasks",
            "1",
            "--types",
            "behaviour_change,feature",
            "--sizes",
            "small",
        ]
    )

    assert code == 0
    _system, prompt, _schema = agents["designer"].requests[0]
    assert "these types: feature, behaviour_change" in prompt
    assert "these sizes: small" in prompt
    (run_dir,) = Path("runs").iterdir()
    report = json.loads((run_dir / "report.json").read_text())
    assert report["limits"] == {
        "types": ["feature", "behaviour_change"],
        "sizes": ["small"],
    }
    assert (
        "Limited to: feature, behaviour_change; small"
        in (run_dir / "report.md").read_text()
    )
    assert "ACCEPTED  Add percentage discounts" in capsys.readouterr().out


def test_a_proposal_outside_the_limits_is_dropped_and_named(
    shop_repo: Path, scripted_agents, capsys
):
    """The designer proposed a feature although only behaviour changes were
    asked for: it does not get through, and nothing is attempted.
    """
    scripted_agents([])

    code = cli.main(
        [
            "run",
            str(shop_repo),
            "--runner",
            "local",
            "--tasks",
            "1",
            "--types",
            "behaviour_change",
        ]
    )

    out = capsys.readouterr().out
    assert code == 1
    assert "attempted 0; accepted 0." in out
    assert "DROPPED (invalid)  Add percentage discounts (type feature was not" in out


def test_without_limits_the_report_says_any(
    shop_repo: Path, scripted_agents, make_impl
):
    scripted_agents([make_impl()])

    cli.main(["run", str(shop_repo), "--runner", "local", "--tasks", "1"])

    (run_dir,) = Path("runs").iterdir()
    report = json.loads((run_dir / "report.json").read_text())
    assert report["limits"] == {"types": [], "sizes": []}
    assert "Limited to: any type; any size" in (run_dir / "report.md").read_text()


@pytest.mark.parametrize(
    "option, value",
    [("--types", "feature,bugfix"), ("--types", ""), ("--sizes", "huge")],
)
def test_an_unknown_type_or_size_is_refused_before_anything_runs(
    shop_repo: Path, option, value, capsys, monkeypatch
):
    """argparse refuses it with exit code 2, before any model is asked or any
    repository is cloned.
    """
    monkeypatch.setattr(
        cli, "client_for_agent", lambda name: pytest.fail("a model was asked for")
    )

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["run", str(shop_repo), "--runner", "local", option, value])

    assert exit_info.value.code == 2
    assert "choose from" in capsys.readouterr().err
    assert not Path("runs").exists()
