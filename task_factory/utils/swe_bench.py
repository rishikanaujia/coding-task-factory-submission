"""Tasks as records in the shape SWE-bench uses
(docs/PLATFORM_SLICES.md, P12).

One record for a task: a line of JSON whose field names and meaning are
those of SWE-bench's published dataset. Many tools that evaluate coding
models read that shape.

This is the record shape and nothing more. It is not a claim that the
official SWE-bench harness runs these records as they are: that harness
knows how to install and test a fixed list of repositories. Each record
therefore also carries, under one key of its own (`task_factory`), how its
repository is installed and tested.

What is validated is what is exported. A record is built only from a stored
package that passes `task_package.check_files`, the check the page and the
package download go through; the patch is the validated patch, unchanged;
test names are written as they were validated and are not rewritten into
another form, because a rewritten name could be one that does not exist.

Plain code: no model, no network, and nothing here knows about users,
workspaces or the database.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from task_factory.utils import task_package
from task_factory.utils.task_package import PackageInvalid

FORMAT = "swe-bench"
RECORDS_FILE = "tasks.jsonl"
README_FILE = "README.md"
MANIFEST_FILE = "manifest.json"

# How test names are written in a record: as the test report gave them when
# the task was validated.
TEST_ID_FORMAT = "junit: <classname>::<name>"

BUG_FIX_LEFT_OUT = (
    "A bug-fix task starts from the base commit plus a planted defect. The "
    "record shape has no place for that, and a reader who ignored an extra "
    "field would get a task whose tests already pass."
)


class LeftOut(Exception):
    """The task cannot be written as a record of this shape. The message
    says why, and is written to be shown.
    """


@dataclass(frozen=True)
class Item:
    """A task to export: its stored package and what names it."""

    task_id: str
    revision: int
    title: str
    # When the revision was made.
    created_at: datetime
    # The package: path -> content, as stored.
    files: object


def _names(value: object, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise PackageInvalid(f"the package's {what} cannot be read")
    return list(value)


def _text(table: Mapping[str, Any], key: str, what: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PackageInvalid(f"the package does not say its {what}")
    return value


def repository_of(source: str, name: str) -> tuple[str, str]:
    """(`repo`, the start of `instance_id`) for a repository's address.

    For an address of the form host/owner/name: "owner/name" and
    "owner__name", as SWE-bench writes them. Otherwise the address itself,
    and the repository's name. Never a credential: anything before an `@` in
    the address is dropped.
    """
    parts = urlsplit(source)
    path = [p for p in parts.path.removesuffix(".git").split("/") if p]
    if parts.scheme in ("http", "https") and parts.hostname and len(path) == 2:
        return "/".join(path), "__".join(_slug(p) for p in path)
    if parts.scheme and parts.hostname:
        port = f":{parts.port}" if parts.port else ""
        clean = f"{parts.scheme}://{parts.hostname}{port}{parts.path}"
        return clean, _slug(name)
    # A local path, as the command line allows: only its name.
    return name, _slug(name)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.") or "repository"


def patch_adding(tests: Mapping[str, str]) -> str:
    """The package's test files as one patch that adds them.

    The engine only accepts tests in files that did not exist, so adding
    them is the whole of the change. Paths are in a fixed order, so the same
    package always gives the same patch.
    """
    chunks: list[str] = []
    for path in sorted(tests):
        content = tests[path]
        lines = content.split("\n")
        ends_with_newline = content.endswith("\n")
        if ends_with_newline:
            lines.pop()
        chunk = [
            f"diff --git a/{path} b/{path}",
            "new file mode 100644",
            "--- /dev/null",
            f"+++ b/{path}",
        ]
        if content:
            count = len(lines)
            chunk.append(f"@@ -0,0 +1{'' if count == 1 else f',{count}'} @@")
            chunk.extend(f"+{line}" for line in lines)
            if not ends_with_newline:
                chunk.append("\\ No newline at end of file")
        chunks.append("\n".join(chunk) + "\n")
    return "".join(chunks)


def record(item: Item, include_patch: bool = True) -> dict[str, Any]:
    """The task as a record. Raises `PackageInvalid` if its package cannot
    be used, and `LeftOut` if it cannot be written in this shape.

    Without `include_patch` the record's `patch` is empty: for a dataset
    that goes to the people or models being tested.
    """
    files = task_package.check_files(item.files)
    if task_package.SETUP_PATCH in files:
        raise LeftOut(BUG_FIX_LEFT_OUT)
    try:
        toml = tomllib.loads(files[task_package.TASK_TOML])
        evidence = json.loads(files[task_package.EVIDENCE])
    except (tomllib.TOMLDecodeError, json.JSONDecodeError):
        raise PackageInvalid("the package's task file cannot be read") from None
    task, repository, environment, tests = (
        toml.get(name) if isinstance(toml.get(name), dict) else {}
        for name in ("task", "repository", "environment", "tests")
    )
    baseline = evidence.get("baseline") if isinstance(evidence, dict) else None
    if not isinstance(baseline, dict):
        raise PackageInvalid("the package's evidence has no baseline")

    fail_to_pass = _names(tests.get("fail_to_pass"), "fail-to-pass tests")
    if not fail_to_pass:
        raise PackageInvalid("the package names no test that must start to pass")
    # Must pass before and after: the new tests that already passed without
    # the patch, and the existing tests that passed reliably when the
    # environment was checked. Each name once, in a fixed order.
    pass_to_pass = sorted(
        {
            *_names(tests.get("pass_to_pass", []), "pass-to-pass tests"),
            *_names(baseline.get("reliably_passing_tests", []), "baseline tests"),
        }
        - set(fail_to_pass)
    )
    base_commit = _text(repository, "base_commit", "base commit")
    repo, prefix = repository_of(
        _text(repository, "source", "repository"), str(repository.get("name") or "")
    )
    test_files = {
        path[len(task_package.TESTS_DIR) :]: content
        for path, content in files.items()
        if path.startswith(task_package.TESTS_DIR)
    }
    return {
        "instance_id": f"{prefix}-{item.task_id[:8]}-r{item.revision}",
        "repo": repo,
        "base_commit": base_commit,
        "problem_statement": files[task_package.INSTRUCTION],
        "hints_text": "",
        "created_at": item.created_at.isoformat(),
        "patch": files[task_package.PATCH] if include_patch else "",
        "test_patch": patch_adding(test_files),
        # SWE-bench keeps these two as text holding a JSON list.
        "FAIL_TO_PASS": json.dumps(fail_to_pass),
        "PASS_TO_PASS": json.dumps(pass_to_pass),
        "version": "",
        "environment_setup_commit": base_commit,
        "task_factory": {
            "task_id": item.task_id,
            "revision": item.revision,
            "title": item.title,
            "type": task.get("type"),
            "size": task.get("size"),
            "python_version": environment.get("python_version"),
            "install_cmd": environment.get("install_cmd"),
            "test_cmd": environment.get("test_cmd"),
            "test_files": sorted(test_files),
            "test_id_format": TEST_ID_FORMAT,
        },
    }


README = """\
# Tasks as SWE-bench style records

`tasks.jsonl` holds one task a line, as JSON. The field names and their
meaning are those of the SWE-bench dataset: `instance_id`, `repo`,
`base_commit`, `problem_statement`, `hints_text`, `created_at`, `patch`,
`test_patch`, `FAIL_TO_PASS`, `PASS_TO_PASS`, `version`,
`environment_setup_commit`.

## What this is not

These records are in the SWE-bench shape. They are not a claim that the
official SWE-bench harness runs them as they are: that harness knows how to
install and test a fixed list of repositories, and these may not be among
them. Each record therefore carries, under `task_factory`, how its own
repository is installed and tested.

## What differs from SWE-bench's own records

- `version` and `hints_text` are empty. `environment_setup_commit` is the
  base commit.
- Test names in `FAIL_TO_PASS` and `PASS_TO_PASS` are written as the test
  report gave them when the task was validated: `<classname>::<name>`, for
  example `tests.test_cart::test_discount`. They are not pytest's file
  form. Run the tests with a JUnit report (`pytest --junitxml=report.xml`)
  and compare with `classname` and `name` of each test case.
- `PASS_TO_PASS` holds the existing tests that passed reliably when the
  repository's environment was checked, and any new test that already
  passed without the patch.
- `test_patch` adds the task's test files. Every one is a new file.

`manifest.json` says what this download was made from, and lists any task
that was left out, with the reason.

## Reproducing a record by hand

1. Clone `repo` and check out `base_commit`.
2. Install it with `task_factory.install_cmd`, on `task_factory.python_version`.
3. Apply `test_patch` with `git apply`. Run `task_factory.test_cmd` on
   `task_factory.test_files`: every test in `FAIL_TO_PASS` fails, or cannot
   yet be collected.
4. Apply `patch` with `git apply`. Run the whole suite: every test in
   `FAIL_TO_PASS` and in `PASS_TO_PASS` passes.
"""


def export(
    items: Iterable[Item], about: Mapping[str, Any], include_patch: bool = True
) -> bytes:
    """A zip of the records, a README and a manifest.

    `about` is put in the manifest as it is: the set and version, say. A
    task that cannot be written in this shape is left out and listed in the
    manifest with the reason. Raises `PackageInvalid`, producing nothing,
    if any package cannot be read, or if every task was left out: a
    download is never silently partial and never empty.
    """
    lines: list[str] = []
    left_out: list[dict[str, Any]] = []
    included: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        try:
            made = record(item, include_patch)
        except LeftOut as reason:
            left_out.append(
                {"task_id": item.task_id, "title": item.title, "reason": str(reason)}
            )
            continue
        if made["instance_id"] in seen:
            raise PackageInvalid("two tasks would have the same instance_id")
        seen.add(made["instance_id"])
        lines.append(json.dumps(made, sort_keys=True, ensure_ascii=False))
        included.append(
            {
                "instance_id": made["instance_id"],
                "task_id": item.task_id,
                "title": item.title,
                "revision": item.revision,
            }
        )
    if not lines:
        raise PackageInvalid(
            "none of these tasks can be written as a SWE-bench style record: "
            + (left_out[0]["reason"] if left_out else "there are none")
        )
    manifest = {
        **about,
        "format": "SWE-bench style records",
        "test_id_format": TEST_ID_FORMAT,
        # Said here as well as by the empty field, so that an empty patch
        # is not taken for a task with nothing to change.
        "reference_patch_included": include_patch,
        "records": included,
        "left_out": left_out,
    }
    return task_package.zip_files(
        {
            RECORDS_FILE: "\n".join(lines) + "\n",
            README_FILE: README,
            MANIFEST_FILE: json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        }
    )
