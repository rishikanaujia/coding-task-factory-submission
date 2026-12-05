"""The engine: repository in, validated task packages out.

It knows nothing about users, workspaces, databases or HTTP, and imports nothing
from the rest of `task_factory`. `tests/test_isolation.py` enforces that, because
it is what lets the engine run from the command line alone and be published as
its own package.
"""
