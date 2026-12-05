"""Helpers shared by the engine and the platform.

Nothing here may import from the rest of `task_factory`: the engine depends on
this package, and the engine must stay usable on its own (docs/TDD.md, 3.4).
"""
