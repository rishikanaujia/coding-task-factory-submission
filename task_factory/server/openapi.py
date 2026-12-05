"""Write the API's OpenAPI description to a file.

The frontend's TypeScript types are generated from `frontend/openapi.json`, so
the two sides share one contract. The file is committed, and a test fails if
it no longer matches the API, which is what stops them drifting apart.

    python -m task_factory.server.openapi frontend/openapi.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from task_factory.server.app import create_app
from task_factory.server.jobs import MemoryQueue
from task_factory.server.ratelimit import MemoryLimiter
from task_factory.server.settings import Settings


def openapi_document() -> dict[str, Any]:
    """The description, built without a database or Redis."""
    settings = Settings(
        database_url="unused", redis_url="unused", app_origin="http://localhost:3000"
    )
    app = create_app(
        settings,
        None,  # type: ignore[arg-type]
        MemoryLimiter(1, 1),
        lambda: True,
        MemoryQueue(),
    )
    return app.openapi()


def render() -> str:
    return json.dumps(openapi_document(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m task_factory.server.openapi <output file>")
        return 2
    Path(args[0]).write_text(render(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
