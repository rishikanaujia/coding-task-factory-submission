"""Administration from the command line: `task-factory-admin`.

There is no open sign-up (docs/PLATFORM_SLICES.md, P1). The first owner of a
workspace is created here, by someone with access to the server; everyone else
joins by invitation.

Also here, because they need the server's encryption keys: making a key, and
moving every stored credential to the newest key so that an old one can be
retired (P2b). Re-encrypting is the one place outside a worker that decrypts,
and it runs only at this command line, never in the API.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
import time
import uuid
from pathlib import Path

import redis
from alembic.config import Config
from alembic.script import ScriptDirectory
from celery import Celery
from dotenv import load_dotenv
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal import mail
from task_factory.dal.models import (
    Email,
    Membership,
    ModelCredential,
    PasswordReset,
    Role,
    SourceCredential,
    User,
    Workspace,
)
from task_factory.dal.session import make_engine, make_session_factory
from task_factory.server import deployment_check, identity, tokens
from task_factory.server.jobs import CHECK_SANDBOX, CeleryQueue
from task_factory.utils.crypto import (
    CryptoError,
    Keyring,
    credential_context,
    generate_key,
    model_context,
)
from task_factory.utils.mail import MailError, address


class AdminError(Exception):
    """An administration command could not be carried out."""


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "workspace"


def _free_slug(db: DbSession, name: str) -> str:
    base = _slug(name)
    slug, number = base, 1
    while db.scalar(select(Workspace.id).where(Workspace.slug == slug)):
        number += 1
        slug = f"{base}-{number}"
    return slug


def create_owner(
    db: DbSession, email: str, password: str, workspace_name: str, name: str = ""
) -> tuple[User, Workspace]:
    """Create a user and a workspace they own. Does not commit.

    Raises `AdminError` if the email is taken or not usable, and
    `identity.PasswordRejected` if the password breaks the rules.
    """
    email = identity.normalise_email(email)
    if "@" not in email or len(email) > 320:
        raise AdminError(f"{email!r} is not an email address")
    if not workspace_name.strip():
        raise AdminError("the workspace needs a name")
    if db.scalar(select(User.id).where(User.email == email)):
        raise AdminError(f"a user with the email {email} already exists")
    identity.check_new_password(password)

    user = User(
        email=email, name=name.strip(), password_hash=identity.hash_password(password)
    )
    workspace = Workspace(
        name=workspace_name.strip(), slug=_free_slug(db, workspace_name)
    )
    db.add_all([user, workspace])
    db.flush()
    db.add(Membership(user_id=user.id, workspace_id=workspace.id, role=Role.OWNER))
    db.flush()
    return user, workspace


def reset_password(db: DbSession, email: str, password: str) -> User:
    """Give a user a new password and end every session they have. Does not
    commit.

    For someone who has forgotten theirs, on a server that does not send
    mail; where it does, they can reset it themselves
    (docs/PLATFORM_SLICES.md, P15). Raises `AdminError` if there is no such
    user, and `identity.PasswordRejected` if the password breaks the rules.
    """
    email = identity.normalise_email(email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        raise AdminError(f"there is no user with the email {email}")
    identity.check_new_password(password)
    user.password_hash = identity.hash_password(password)
    # A reset link asked for earlier must not outlive the change.
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    # Whoever knew the old password, or held a session, is signed out.
    identity.end_all_sessions(db, user.id)
    tokens.revoke_all(db, user.id)
    db.flush()
    return user


def reencrypt_credentials(db: DbSession, keyring: Keyring) -> tuple[int, int]:
    """Move every stored credential to the newest key. Does not commit.

    Returns (re-encrypted, already on the newest key). Raises `AdminError`,
    changing nothing, if any credential cannot be decrypted: retiring a key
    after a partial run would lose the ones left behind.
    """
    newest = keyring.newest
    moved = current = 0
    unreadable: list[str] = []
    # Every kind of stored secret: repository tokens and model keys. Each is
    # tied to its own kind of record, so each has its own context.
    stored = [
        (credential, credential_context(credential.workspace_id, credential.id))
        for credential in db.scalars(select(SourceCredential))
    ] + [
        (model, model_context(model.workspace_id, model.id))
        for model in db.scalars(select(ModelCredential))
    ]
    for credential, context in stored:
        if credential.key_version == newest:
            current += 1
            continue
        try:
            secret = keyring.decrypt(
                bytes(credential.secret), credential.key_version, context
            )
        except CryptoError as exc:
            unreadable.append(f"{credential.name} ({exc})")
            continue
        credential.secret, credential.key_version = keyring.encrypt(secret, context)
        moved += 1
    if unreadable:
        db.rollback()
        raise AdminError(
            "nothing was changed: these credentials cannot be decrypted with "
            "the configured keys: " + "; ".join(unreadable)
        )
    db.flush()
    return moved, current


# How long the command waits for a worker to send the test message.
TEST_MAIL_WAIT_S = 60


def queue_test_email(db: DbSession, to: str) -> uuid.UUID:
    """Store a test message to `to`, to be sent the way every message is:
    by a worker. Does not commit. Raises `AdminError` if the address is not
    one.

    Sent through the worker on purpose: it is the worker that holds the
    mail server's password, so this checks the settings that will be used.
    """
    try:
        address(to)
    except MailError as exc:
        raise AdminError(str(exc)) from None
    email = mail.queue(
        db,
        mail.TEST,
        to.strip(),
        "A test message from Task Factory",
        "This is a test message from Task Factory. If you are reading it, "
        f"the server can send mail.\n\nThe application is at {mail.ORIGIN}\n",
    )
    return email.id


def wait_for_test_email(
    factory: sessionmaker[DbSession],
    email_id: uuid.UUID,
    wait_s: float = TEST_MAIL_WAIT_S,
    pause_s: float = 1.0,
) -> str:
    """Wait for a worker to send the test message and say how it went.
    Raises `AdminError` if it failed or nothing picked it up.
    """
    deadline = time.monotonic() + wait_s
    while True:
        with factory() as db:
            found = db.execute(
                select(Email.status, Email.error, Email.to_address).where(
                    Email.id == email_id
                )
            ).first()
        if found is None:
            raise AdminError("the test message is no longer stored")
        if found.status == mail.SENT:
            return f"Sent a test message to {found.to_address}."
        if found.status == mail.FAILED or (found.error and time.monotonic() > deadline):
            raise AdminError(f"the test message was not sent: {found.error}")
        if time.monotonic() > deadline:
            raise AdminError(
                "no worker sent the test message within "
                f"{int(wait_s)} seconds. Is a worker running, and can it reach "
                "the queue?"
            )
        time.sleep(pause_s)


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if getpass.getpass("Password again: ") != first:
        raise AdminError("the two passwords are not the same")
    return first


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="task-factory-admin",
        description="Administer a Task Factory installation.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    owner = sub.add_parser(
        "create-owner",
        help="Create a user and a workspace they own",
        description=(
            "Create the first user of a new workspace, as its owner. Reads the "
            "database address from DATABASE_URL. Asks for the password without "
            "showing it."
        ),
    )
    owner.add_argument("--email", required=True)
    owner.add_argument("--workspace", required=True, help="Name of the new workspace")
    owner.add_argument("--name", default="", help="The user's name")
    owner.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from standard input, for scripts",
    )
    reset = sub.add_parser(
        "reset-password",
        help="Set a new password for a user who has forgotten theirs",
        description=(
            "Set a new password for a user and sign them out everywhere. Asks "
            "for the password without showing it."
        ),
    )
    reset.add_argument("--email", required=True)
    reset.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from standard input, for scripts",
    )
    key = sub.add_parser(
        "generate-key",
        help="Print a new encryption key for ENCRYPTION_KEYS",
        description=(
            "Print a new random key in the form ENCRYPTION_KEYS takes. Nothing "
            "is stored: put the line in the server's environment yourself. To "
            "change the key later, add a second one with a higher number."
        ),
    )
    key.add_argument(
        "--version", type=int, default=1, help="The key's number (default 1)"
    )
    sub.add_parser(
        "reencrypt-credentials",
        help="Move every stored credential to the newest key",
        description=(
            "Re-encrypt every stored credential with the highest-numbered key "
            "in ENCRYPTION_KEYS. Run it after adding a new key; when it reports "
            "none left on an older key, that key can be removed."
        ),
    )
    test_mail = sub.add_parser(
        "send-test-email",
        help="Send a test message, to check the mail settings",
        description=(
            "Queue a test message and wait for a worker to send it, which "
            "checks the mail settings the worker really uses (SMTP_HOST, "
            "MAIL_FROM and the rest). Needs a running worker."
        ),
    )
    test_mail.add_argument("--to", required=True, help="The address to send it to")
    sub.add_parser(
        "check-deployment",
        help="Check everything a production installation depends on",
        description=(
            "Ask the database, Redis, a worker, the scheduler, the sandbox, "
            "mail and the backups whether each is as a production "
            "installation needs, and print one line for each. Exits with an "
            "error if anything required is not. Needs a running worker to "
            "look at the sandbox. See docs/DEPLOYMENT.md."
        ),
    )
    return parser


def _check_deployment() -> tuple[str, bool]:
    """Run the installation check against what this process is set to use."""
    env = os.environ
    redis_url = (env.get("REDIS_URL") or "").strip()
    if not redis_url:
        raise AdminError("set REDIS_URL")
    factory = _database()
    client = redis.Redis.from_url(redis_url, socket_timeout=5)
    celery = Celery(broker=redis_url)

    def migration() -> str | None:
        with factory() as db:
            return db.execute(text("SELECT version_num FROM alembic_version")).scalar()

    def head() -> str | None:
        return ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()

    lines = deployment_check.check(
        env,
        migration=migration,
        head=head,
        redis_get=client.get,
        ping_workers=lambda: len(celery.control.ping(timeout=3) or []),
        ask_sandbox=lambda report_id: celery.send_task(CHECK_SANDBOX, args=[report_id]),
    )
    return deployment_check.render(lines), deployment_check.passed(lines)


def _send_test_email(args: argparse.Namespace) -> str:
    factory = _database()
    redis_url = (os.environ.get("REDIS_URL") or "").strip()
    if not redis_url:
        raise AdminError("set REDIS_URL")
    with factory() as db:
        email_id = queue_test_email(db, args.to)
        # Committed before the job is sent: a worker must find the message.
        db.commit()
    CeleryQueue(redis_url).send_email(email_id)
    return wait_for_test_email(factory, email_id)


def _database() -> sessionmaker[DbSession]:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise AdminError("set DATABASE_URL")
    return make_session_factory(make_engine(url))


def _create_owner(args: argparse.Namespace) -> str:
    factory = _database()
    password = _read_password(args.password_stdin)
    with factory() as db:
        user, workspace = create_owner(
            db, args.email, password, args.workspace, args.name
        )
        db.commit()
        return f"Created {user.email} as owner of workspace {workspace.name!r}."


def _reset_password(args: argparse.Namespace) -> str:
    factory = _database()
    password = _read_password(args.password_stdin)
    with factory() as db:
        user = reset_password(db, args.email, password)
        db.commit()
        return f"Set a new password for {user.email} and ended their sessions."


def _reencrypt() -> str:
    keyring = Keyring.from_text(os.environ.get("ENCRYPTION_KEYS"))
    newest = keyring.newest
    with _database()() as db:
        moved, current = reencrypt_credentials(db, keyring)
        db.commit()
    return (
        f"Re-encrypted {moved} credential(s) with key {newest}; "
        f"{current} already used it."
    )


def main(argv: list[str] | None = None) -> int:
    load_dotenv(Path.cwd() / ".env")
    args = build_parser().parse_args(argv)
    try:
        if args.command == "generate-key":
            if args.version < 1:
                raise AdminError("the version must be 1 or more")
            # The key is the command's output, and goes only to this terminal.
            print(f"{args.version}:{generate_key()}")
            return 0
        if args.command == "check-deployment":
            report, ok = _check_deployment()
            print(report)
            return 0 if ok else 1
        if args.command == "reencrypt-credentials":
            message = _reencrypt()
        elif args.command == "send-test-email":
            message = _send_test_email(args)
        elif args.command == "reset-password":
            message = _reset_password(args)
        else:
            message = _create_owner(args)
    except (AdminError, identity.PasswordRejected, CryptoError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
