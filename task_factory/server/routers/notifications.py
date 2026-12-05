"""A person's notifications and their choice of which to get
(docs/PLATFORM_SLICES.md, P6d).

No route here takes a user id: each acts on whoever is signed in. A
notification is listed through its workspace's route, so the membership
check that guards everything else guards it too: someone removed from a
workspace no longer sees what it told them.

Notifications are written elsewhere, by `dal/notifications.py`, in the
transaction that records the event. This module only reads them and marks
them read.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import notifications
from task_factory.dal.models import Notification, NotificationPreference
from task_factory.server import mailing
from task_factory.server.deps import AppSettings, CurrentUser, Db, WorkspaceMember
from task_factory.server.errors import ApiError
from task_factory.server.schemas import (
    ErrorOut,
    NotificationList,
    NotificationOut,
    NotificationPreferenceOut,
    NotificationPreferences,
    NotificationsRead,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["notifications"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 404, 422)}

PAGE_MAX = 100


def _mine(access) -> tuple:
    return (
        Notification.user_id == access.user_id,
        Notification.workspace_id == access.workspace.id,
    )


def _unread(db: DbSession, access) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Notification)
            .where(*_mine(access), Notification.read_at.is_(None))
        )
        or 0
    )


@router.get(
    "/workspaces/{workspace_id}/notifications",
    response_model=NotificationList,
    responses=_ERRORS,
)
def list_notifications(
    access: WorkspaceMember,
    db: Db,
    unread: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=0, le=PAGE_MAX)] = 50,
) -> NotificationList:
    """The caller's own notifications in this workspace, newest first, with
    how many are unread. `limit=0` asks for the count alone.
    """
    rows = []
    if limit:
        query = select(Notification).where(*_mine(access))
        if unread:
            query = query.where(Notification.read_at.is_(None))
        rows = db.scalars(
            query.order_by(Notification.created_at.desc(), Notification.id).limit(limit)
        ).all()
    return NotificationList(
        notifications=[
            NotificationOut(
                id=row.id,
                kind=row.kind,
                title=row.title,
                body=row.body,
                link=row.link,
                created_at=row.created_at,
                read=row.read_at is not None,
            )
            for row in rows
        ],
        unread=_unread(db, access),
    )


@router.post(
    "/workspaces/{workspace_id}/notifications/read",
    response_model=NotificationList,
    responses=_ERRORS,
)
def mark_read(
    body: NotificationsRead, access: WorkspaceMember, db: Db
) -> NotificationList:
    """Mark the caller's own notifications as read: the ones named, or all
    of them. An id that is not the caller's, or not in this workspace,
    changes nothing.
    """
    conditions = [*_mine(access), Notification.read_at.is_(None)]
    if body.ids is not None:
        conditions.append(Notification.id.in_(body.ids))
    db.execute(
        update(Notification).where(*conditions).values(read_at=datetime.now(UTC))
    )
    db.flush()
    return list_notifications(access, db, False, 50)


def _preferences(db: DbSession, user_id, settings) -> NotificationPreferences:
    chosen = {
        kind: (in_app, email)
        for kind, in_app, email in db.execute(
            select(
                NotificationPreference.kind,
                NotificationPreference.in_app,
                NotificationPreference.email,
            ).where(NotificationPreference.user_id == user_id)
        )
    }
    return NotificationPreferences(
        preferences=[
            NotificationPreferenceOut(
                kind=kind,
                # In the application: on unless switched off. By email: off
                # unless switched on.
                in_app=chosen.get(kind, (True, False))[0],
                email=chosen.get(kind, (True, False))[1],
            )
            for kind in notifications.KINDS
        ],
        email_available=mailing.can_send(settings),
    )


@router.get(
    "/account/notification-preferences",
    response_model=NotificationPreferences,
    responses=_ERRORS,
)
def read_preferences(
    user: CurrentUser, db: Db, settings: AppSettings
) -> NotificationPreferences:
    """Which kinds the caller is told about, in the application and by
    email.
    """
    return _preferences(db, user.id, settings)


@router.put(
    "/account/notification-preferences",
    response_model=NotificationPreferences,
    responses=_ERRORS,
)
def save_preferences(
    body: NotificationPreferences, user: CurrentUser, db: Db, settings: AppSettings
) -> NotificationPreferences:
    """Save the caller's choice for the kinds named. A kind left out stays
    as it is. Switching one off stops new notifications of that kind; it
    removes none.

    "By email" can be switched on only where this server sends mail: a
    choice that could never take effect is refused, not stored.
    """
    wants_mail = any(choice.email for choice in body.preferences)
    if wants_mail and not mailing.can_send(settings):
        raise ApiError(
            409,
            "mail_not_configured",
            "This server does not send mail, so notifications cannot be sent by email.",
        )
    for choice in body.preferences:
        values = {"in_app": choice.in_app, "email": choice.email}
        db.execute(
            insert(NotificationPreference)
            .values(user_id=user.id, kind=choice.kind, **values)
            .on_conflict_do_update(index_elements=["user_id", "kind"], set_=values)
        )
    db.flush()
    return _preferences(db, user.id, settings)
