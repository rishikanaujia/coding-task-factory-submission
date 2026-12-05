"""Tests for search within a workspace."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import RevisionOrigin, Role, TaskStatus
from task_factory.dal.revisions import add_revision
from task_factory.server import admin
from task_factory.server.routers.search import excerpt
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_tasks import _package, _run, _task
from task_factory.utils.task_package import search_parts

REQUIREMENT = (
    "# Add vouchers\n\nA voucher reduces the price of an order by a fixed amount. "
    "An expired voucher is refused with a clear message.\n"
)
TESTS = (
    "def test_voucher_reduces_total():\n    assert True\n\n\n"
    "async def test_expired():\n    pass\n"
)


def _url(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/search"


def _find(client, owner, q: str, **params):
    return client.get(_url(owner), params={"q": q, **params})


def _voucher_task(db: DbSession, run, **values):
    return _task(
        db,
        run,
        title="Support gift codes",
        package=_package(
            **{
                "instruction.md": REQUIREMENT,
                "tests/tests/test_discount.py": None,
                "tests/tests/test_voucher.py": TESTS,
            }
        ),
        **values,
    )


# --- what a package is found by ------------------------------------------------------


def test_a_package_is_found_by_its_requirement_and_the_names_of_its_tests():
    """The test files' paths and the test functions in them, plain or async.
    Nothing else of a test file, and nothing of the patch.
    """
    requirement, tests = search_parts(
        _package(**{"tests/tests/test_voucher.py": TESTS, "tests/conftest.py": "x = 1"})
    )

    assert requirement.startswith("# Add discounts")
    assert tests.splitlines() == [
        "conftest.py",
        "tests/test_discount.py",
        "test_a",
        "tests/test_voucher.py",
        "test_voucher_reduces_total",
        "test_expired",
    ]


@pytest.mark.parametrize("files", [None, [], "x", {"instruction.md": 5}, {1: "x"}])
def test_a_package_of_the_wrong_shape_has_nothing_to_find_and_does_not_fail(files):
    """It must not stop a task from being stored."""
    assert search_parts(files) == ("", "")


def test_an_excerpt_is_the_text_around_the_first_match():
    """Cut at spaces, with a mark where something was left out, and with
    line breaks made into spaces.
    """
    text = "start " + "word " * 40 + "the voucher\nis here " + "more " * 40 + "end"

    cut = excerpt(text, ["VOUCHER"])

    assert "the voucher is here" in cut
    assert cut.startswith("…") and cut.endswith("…")
    assert len(cut) < 180
    assert excerpt("short voucher text", ["voucher"]) == "short voucher text"
    assert excerpt("nothing", ["voucher"]) is None


# --- tasks ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query, where",
    [
        ("gift", ["title"]),
        ("cart.py", ["area"]),
        ("expired voucher", ["requirement", "test"]),
        ("test_voucher_reduces", ["test"]),
        ("GIFT fixed", ["title", "requirement"]),
    ],
)
def test_a_task_is_found_by_its_title_area_requirement_and_test_names(
    signed_in, owner, db, query, where
):
    """Whatever the case, with every word found somewhere, and the answer
    says where.
    """
    task = _voucher_task(db, _run(db, owner[1]))
    _task(db, _run(db, owner[1], "other"), title="Round totals", area="src/money.py")

    body = _find(signed_in, owner, query).json()

    assert body["task_count"] == 1
    (hit,) = body["tasks"]
    assert hit["id"] == str(task.id)
    assert hit["matched_in"] == where
    assert hit["repository"]["name"] == "shop"


def test_a_requirement_match_comes_with_the_text_around_it_and_a_test_with_its_name(
    signed_in, owner, db
):
    """So the page can show why the task was found."""
    _voucher_task(db, _run(db, owner[1]))

    by_text = _find(signed_in, owner, "refused").json()["tasks"][0]
    by_test = _find(signed_in, owner, "test_expired").json()["tasks"][0]

    assert "voucher is refused with a clear message" in by_text["excerpt"]
    assert by_text["test"] is None
    assert by_test["test"] == "test_expired"
    assert by_test["excerpt"] is None


def test_every_word_must_be_found(signed_in, owner, db):
    """One word that is nowhere finds nothing."""
    _voucher_task(db, _run(db, owner[1]))

    assert _find(signed_in, owner, "voucher nowhere").json()["task_count"] == 0


def test_what_is_typed_is_text_not_a_pattern(signed_in, owner, db):
    """`%` and `_` match themselves."""
    _task(db, _run(db, owner[1]), title="Give 100% off")
    _task(db, _run(db, owner[1], "b"), title="Rename snake_case fields")

    def titles(q: str) -> list[str]:
        return [t["title"] for t in _find(signed_in, owner, q).json()["tasks"]]

    assert titles("100%") == ["Give 100% off"]
    assert titles("e_c") == ["Rename snake_case fields"]
    assert titles("%%") == []
    assert titles("__") == []


def test_a_task_is_found_by_what_its_current_revision_says(signed_in, owner, db):
    """After an edit it is found by the new requirement and no longer by the
    old one.
    """
    task = _voucher_task(db, _run(db, owner[1]))

    add_revision(
        db,
        task.id,
        task.workspace_id,
        _package(**{"instruction.md": "# Coupons\n\nA coupon halves the price.\n"}),
        RevisionOrigin.EDIT,
    )
    db.flush()

    assert _find(signed_in, owner, "coupon").json()["task_count"] == 1
    assert _find(signed_in, owner, "voucher").json()["task_count"] == 0


def test_a_task_the_checks_rejected_is_found_by_its_title_with_its_status(
    signed_in, owner, db
):
    """It has no requirement to search. A task not yet decided is not found."""
    run = _run(db, owner[1])
    _task(db, run, 1, TaskStatus.REJECTED, title="Rejected gift idea")
    _task(db, run, 2, TaskStatus.PENDING, title="Pending gift idea")

    (hit,) = _find(signed_in, owner, "gift").json()["tasks"]

    assert (hit["title"], hit["status"], hit["review_status"]) == (
        "Rejected gift idea",
        "rejected",
        None,
    )


# --- runs and repositories -----------------------------------------------------------


def test_a_run_is_found_by_its_identifier_or_by_a_task_it_holds(signed_in, owner, db):
    """And says which: its identifier matched, or how many of its tasks did."""
    run = _run(db, owner[1])
    _voucher_task(db, run)
    other = _run(db, owner[1], "other")

    by_id = _find(signed_in, owner, str(other.id)[:13]).json()
    by_task = _find(signed_in, owner, "voucher").json()

    assert [(r["id"], r["matched_id"]) for r in by_id["runs"]] == [
        (str(other.id), True)
    ]
    (hit,) = by_task["runs"]
    assert (hit["id"], hit["matched_id"], hit["matching_tasks"]) == (
        str(run.id),
        False,
        1,
    )
    assert hit["repository"]["name"] == "shop"


def test_a_repository_is_found_by_its_name_or_its_address(signed_in, owner, db):
    """In name order."""
    _run(db, owner[1], "zebra")
    _run(db, owner[1], "apple")

    assert [
        r["name"] for r in _find(signed_in, owner, "acme").json()["repositories"]
    ] == ["apple", "zebra"]
    assert _find(signed_in, owner, "zeb").json()["repository_count"] == 1


def test_one_kind_can_be_asked_for_and_the_counts_are_of_everything(
    signed_in, owner, db
):
    """The tabs show every count, whichever is open. More than a page of
    matches is counted in full.
    """
    run = _run(db, owner[1])
    for position in range(1, 26):
        _task(db, run, position, title=f"Shop item {position}")

    everything = _find(signed_in, owner, "shop").json()
    only = _find(signed_in, owner, "shop", kind="repositories").json()

    assert (everything["task_count"], len(everything["tasks"])) == (25, 20)
    assert everything["tasks"][0]["title"] == "Shop item 25"
    assert only["task_count"] == 25 and only["tasks"] == [] and only["runs"] == []
    assert [r["name"] for r in only["repositories"]] == ["shop"]


# --- limits and access ---------------------------------------------------------------


@pytest.mark.parametrize("q", ["", " ", "a", " a "])
def test_a_query_that_is_too_short_is_refused(signed_in, owner, q):
    """One letter matches nearly everything."""
    response = _find(signed_in, owner, q)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "query_too_short"


def test_a_query_that_is_too_long_or_names_an_unknown_kind_is_refused(signed_in, owner):
    """Neither is a search anyone typed."""
    assert _find(signed_in, owner, "x" * 201).status_code == 422
    assert _find(signed_in, owner, "shop", kind="users").status_code == 422
    assert signed_in.get(_url(owner)).status_code == 422


def test_search_needs_a_session(client, owner):
    """401 without one."""
    assert _find(client, owner, "shop").status_code == 401


def test_a_viewer_can_search(signed_in, owner, client, db):
    """Search shows nothing a list does not."""
    _voucher_task(db, _run(db, owner[1]))
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    assert _find(client, owner, "voucher").json()["task_count"] == 1


def test_another_workspaces_content_is_never_found(signed_in, owner, client, db):
    """Neither by searching one's own workspace nor by naming theirs."""
    _voucher_task(db, _run(db, owner[1]))
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")

    mine = _find(client, other, "voucher").json()
    acme = _find(client, other, "acme").json()

    assert _find(client, owner, "voucher").status_code == 404
    assert (mine["task_count"], mine["run_count"], mine["tasks"], mine["runs"]) == (
        0,
        0,
        [],
        [],
    )
    assert (acme["repository_count"], acme["repositories"]) == (0, [])
