"""Search within a workspace (docs/PLATFORM_SLICES.md, P6e).

Finds tasks, runs and repositories that contain every word typed, whatever
the case. It is plain matching, newest first: there is no relevance ranking
and the answer does not claim one.

Only the workspace in the path is searched, through the same membership
check as every other route; nothing in a query can widen that. What is typed
is text: `%` and `_` match themselves.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Repository, Run, Task, TaskStatus
from task_factory.server.deps import Db, WorkspaceMember
from task_factory.server.errors import ApiError
from task_factory.server.schemas import (
    ErrorOut,
    RepositoryHit,
    RepositoryRef,
    RunHit,
    SearchKind,
    SearchOut,
    TaskHit,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["search"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 404, 422)}

# One letter matches nearly everything; a longer query than this is not a
# search anyone typed.
MIN_QUERY, MAX_QUERY = 2, 200
# How many of a kind are returned: when every kind is shown, and when one is
# asked for.
PAGE, PAGE_OF_ONE_KIND = 20, 100
# Characters of a requirement shown on each side of a match.
EXCERPT_SIDE = 80

# Only tasks that were decided are found, as in the task library.
_DECIDED = (TaskStatus.ACCEPTED, TaskStatus.REJECTED)


def _has(column, word: str):
    return column.icontains(word, autoescape=True)


def _task_matches(words: list[str]):
    """Every word is somewhere in what a task is found by."""
    return and_(
        *(
            or_(
                _has(Task.title, word),
                _has(Task.area, word),
                _has(Task.search_requirement, word),
                _has(Task.search_tests, word),
            )
            for word in words
        )
    )


def excerpt(text: str, words: list[str]) -> str | None:
    """The part of `text` around the first place any word is found, cut at
    spaces where it can be, with "…" where something was left out.
    """
    lower = text.lower()
    places = [at for at in (lower.find(word.lower()) for word in words) if at >= 0]
    if not places:
        return None
    start = max(0, min(places) - EXCERPT_SIDE)
    end = min(len(text), min(places) + EXCERPT_SIDE)
    if start > 0:
        space = text.find(" ", start, min(places))
        start = space + 1 if space >= 0 else start
    if end < len(text):
        space = text.rfind(" ", min(places), end)
        end = space if space > min(places) else end
    cut = " ".join(text[start:end].split())
    return ("…" if start > 0 else "") + cut + ("…" if end < len(text) else "")


def _task_hit(task: Task, repository: Repository, words: list[str]) -> TaskHit:
    def found(text: str) -> bool:
        return any(word.lower() in text.lower() for word in words)

    tests = [name for name in task.search_tests.splitlines() if found(name)]
    matched = [
        name
        for name, hit in (
            ("title", found(task.title)),
            ("area", found(task.area)),
            ("requirement", found(task.search_requirement)),
            ("test", bool(tests)),
        )
        if hit
    ]
    return TaskHit(
        id=task.id,
        title=task.title,
        type=task.type,
        size=task.size,
        area=task.area,
        status=task.status.value,
        review_status=task.review_status.value if task.review_status else None,
        repository=RepositoryRef(id=repository.id, name=repository.name),
        matched_in=matched,
        excerpt=excerpt(task.search_requirement, words),
        test=tests[0] if tests else None,
    )


def _count(db: DbSession, table, condition) -> int:
    return db.scalar(select(func.count()).select_from(table).where(condition)) or 0


@router.get("/search", response_model=SearchOut, responses=_ERRORS)
def search(
    access: WorkspaceMember,
    db: Db,
    q: Annotated[str, Query(max_length=MAX_QUERY)],
    kind: Annotated[SearchKind | None, Query()] = None,
) -> SearchOut:
    """Tasks, runs and repositories that contain every word of `q`."""
    query = " ".join(q.split())
    if len(query) < MIN_QUERY:
        raise ApiError(
            422, "query_too_short", f"Type at least {MIN_QUERY} characters to search."
        )
    words = query.split()
    workspace_id = access.workspace.id
    limit = PAGE_OF_ONE_KIND if kind else PAGE

    def wanted(name: SearchKind) -> bool:
        return kind is None or kind == name

    tasks_where = and_(
        Task.workspace_id == workspace_id,
        Task.status.in_(_DECIDED),
        _task_matches(words),
    )
    # A run is found by its identifier, or by holding a task that matches.
    run_id = cast(Run.id, String)
    id_matches = and_(*(_has(run_id, word) for word in words))
    matching_tasks = (
        select(func.count())
        .select_from(Task)
        .where(Task.run_id == Run.id, tasks_where)
        .correlate(Run)
        .scalar_subquery()
    )
    runs_where = and_(
        Run.workspace_id == workspace_id, or_(id_matches, matching_tasks > 0)
    )
    repositories_where = and_(
        Repository.workspace_id == workspace_id,
        *(
            or_(_has(Repository.name, word), _has(Repository.address, word))
            for word in words
        ),
    )

    tasks = runs = repositories = []
    if wanted("tasks"):
        tasks = db.execute(
            select(Task, Repository)
            .join(Repository, Repository.id == Task.repository_id)
            .where(tasks_where)
            # When it was decided, as the task library orders them. Tasks
            # of one run are created together and share a creation time.
            .order_by(Task.finished_at.desc().nulls_last(), Task.id)
            .limit(limit)
        ).all()
    if wanted("runs"):
        runs = db.execute(
            select(Run, Repository, id_matches.label("matched_id"), matching_tasks)
            .join(Repository, Repository.id == Run.repository_id)
            .where(runs_where)
            .order_by(Run.queued_at.desc(), Run.id)
            .limit(limit)
        ).all()
    if wanted("repositories"):
        repositories = db.scalars(
            select(Repository)
            .where(repositories_where)
            .order_by(Repository.name, Repository.id)
            .limit(limit)
        ).all()

    return SearchOut(
        query=query,
        task_count=_count(db, Task, tasks_where),
        run_count=_count(db, Run, runs_where),
        repository_count=_count(db, Repository, repositories_where),
        tasks=[_task_hit(task, repository, words) for task, repository in tasks],
        runs=[
            RunHit(
                id=run.id,
                status=run.status.value,
                repository=RepositoryRef(id=repository.id, name=repository.name),
                queued_at=run.queued_at,
                matched_id=bool(matched_id),
                matching_tasks=count or 0,
            )
            for run, repository, matched_id, count in runs
        ],
        repositories=[
            RepositoryHit(id=r.id, name=r.name, address=r.address) for r in repositories
        ],
    )
