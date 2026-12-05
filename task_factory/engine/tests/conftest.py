"""Shared fixtures: small git repositories built in a temp folder.

Engine tests that need a repository use these, so they need no network and no
checked-in fixture repository.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

RepoFactory = Callable[..., Path]

# Settings a developer may have in their shell or .env that would change what
# the command line does.
_SETTING_PREFIXES = (
    "TASK_FACTORY_",
    "REASONING_",
    "NON_REASONING_",
    "DEFAULT_MODELS_",
    "OPENAI_COMPATIBLE_HOSTS",
)


@pytest.fixture
def isolated_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the command line in an empty folder with a clean environment.

    Scratch files and run output land in the folder, no `.env` is picked up,
    and no setting from the developer's shell changes the result. Every test
    module that calls `cli.main` must use this: without it a test once loaded
    the real `.env` and sent requests to a real model endpoint.

    Not applied to every test automatically, because the opt-in container and
    live-model tests are switched on by environment variables this removes.
    """
    from task_factory.engine import cli

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    for name in list(os.environ):
        if name.startswith(_SETTING_PREFIXES):
            monkeypatch.delenv(name)
    # Defence in depth: even if a .env were found, it must not be loaded.
    monkeypatch.setattr(cli, "load_dotenv", lambda *args, **kwargs: False)


# A tiny project with one module and one passing test, in the src layout both
# development repositories use.
SHOP_FILES = {
    "README.md": "# shop\nA tiny shopping cart.\n",
    "src/shop/__init__.py": "",
    "src/shop/cart.py": (
        "def total(prices):\n"
        '    """Sum of the item prices."""\n'
        "    return sum(prices)\n"
    ),
    "tests/test_cart.py": (
        "from shop.cart import total\n\n\n"
        "def test_total():\n    assert total([1, 2]) == 3\n\n\n"
        "def test_total_of_nothing():\n    assert total([]) == 0\n"
    ),
}


def _git(repo: Path, *args: str) -> str:
    """Run git in `repo` with a fixed identity, so commits work on any machine."""
    proc = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


@pytest.fixture
def make_repo(tmp_path: Path) -> RepoFactory:
    """Create a committed git repository from a mapping of path to content."""
    counter = 0

    def factory(files: dict[str, str], name: str = "repo") -> Path:
        nonlocal counter
        counter += 1
        repo = tmp_path / f"{name}-{counter}"
        repo.mkdir()
        _write(repo, files)
        _git(repo, "init", "--quiet", "--initial-branch=main")
        _git(repo, "add", "--all")
        _git(repo, "commit", "--quiet", "-m", "Initial commit")
        return repo

    return factory


@pytest.fixture
def commit_files() -> Callable[[Path, dict[str, str], str], str]:
    """Add or change files in a repository and commit. Returns the new commit."""

    def commit(repo: Path, files: dict[str, str], message: str = "Change") -> str:
        _write(repo, files)
        _git(repo, "add", "--all")
        _git(repo, "commit", "--quiet", "-m", message)
        return _git(repo, "rev-parse", "HEAD")

    return commit


@pytest.fixture
def shop_repo(make_repo: RepoFactory) -> Path:
    """A committed repository with one module and two passing tests."""
    return make_repo(SHOP_FILES, name="shop")


# --- a task on the shop repository, in valid and broken forms -----------------

CART = SHOP_FILES["src/shop/cart.py"]

DISCOUNT_EDIT = {
    "path": "src/shop/cart.py",
    "old_text": "    return sum(prices)\n",
    "new_text": (
        "    return sum(prices)\n\n\n"
        "def apply_discount(amount, percent):\n"
        '    """Return ``amount`` reduced by ``percent`` percent."""\n'
        "    if not 0 <= percent <= 100:\n"
        '        raise ValueError("percent must be between 0 and 100")\n'
        "    return amount * (100 - percent) / 100\n"
    ),
}

DISCOUNT_TESTS = (
    "import pytest\n\n"
    "from shop.cart import apply_discount\n\n\n"
    "def test_discount_reduces_amount():\n"
    "    assert apply_discount(200, 25) == 150\n\n\n"
    "def test_discount_rejects_out_of_range_percent():\n"
    "    with pytest.raises(ValueError):\n"
    "        apply_discount(100, 120)\n"
)

DISCOUNT_INSTRUCTION = (
    "Add `apply_discount(amount, percent)` to `shop/cart.py`. It returns the "
    "amount reduced by the given percentage, and raises `ValueError` when percent "
    "is outside 0 to 100."
)


@pytest.fixture
def discount_spec():
    """The proposal behind the discount task."""
    from task_factory.engine.models import TaskSize, TaskSpec, TaskType

    return TaskSpec(
        title="Add percentage discounts",
        type=TaskType.FEATURE,
        size=TaskSize.SMALL,
        area="src/shop/cart.py",
        summary="Reduce an amount by a percentage, rejecting invalid percentages.",
        target_files=["src/shop/cart.py"],
        target_definitions=["total"],
    )


@pytest.fixture
def make_impl():
    """Build an author's answer for the discount task, with parts overridable.

    With no arguments it is a valid task: its tests fail before the change and
    pass after, and nothing else breaks.
    """
    from task_factory.engine.models import Implementation

    def factory(
        *,
        instruction: str = DISCOUNT_INSTRUCTION,
        edits: list[dict] | None = None,
        new_files: list[dict] | None = None,
        tests: str = DISCOUNT_TESTS,
        test_path: str = "tests/test_discount.py",
    ) -> Implementation:
        return Implementation.model_validate(
            {
                "instruction": instruction,
                "edits": [DISCOUNT_EDIT] if edits is None else edits,
                "new_files": new_files or [],
                "test_files": [{"path": test_path, "content": tests}],
            }
        )

    return factory


@pytest.fixture
def solver_answers():
    """A solver's two answers for the discount task: the file it wants to read,
    then a change. With no arguments the change is a correct solution.
    """
    from task_factory.engine.models import FileRequest, Solution

    def factory(edits: list[dict] | None = None, paths: list[str] | None = None):
        return [
            FileRequest(paths=["src/shop/cart.py"] if paths is None else paths),
            Solution.model_validate(
                {"edits": [DISCOUNT_EDIT] if edits is None else edits}
            ),
        ]

    return factory
