"""Background workers: the long work the API hands over.

May import `engine`, `dal` and `utils`, and is the only platform package that
imports the engine (docs/TDD.md, section 3). It never imports the API.
"""
