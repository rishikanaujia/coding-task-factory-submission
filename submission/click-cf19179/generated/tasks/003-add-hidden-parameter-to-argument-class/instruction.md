Add a `hidden` keyword parameter to the `click.Argument` constructor (in `src/click/core.py`), mirroring `hidden` on `click.Option`.

Behaviour:

- Signature: `Argument(param_decls, required=None, help=None, hidden=False, **attrs)`. `hidden` is a bool and defaults to `False`. With the default, nothing about existing behaviour changes.
- The value is exposed as the instance attribute `hidden` (`False` by default, `True` when requested).
- The `@click.argument(...)` decorator accepts `hidden=True` and passes it through to `Argument`.
- When `hidden=True`, the argument must not contribute any entry to the help output produced by `--help`. In particular, a `help` string given to a hidden argument must not appear anywhere in the help text. The argument's `get_help_record(ctx)` must return `None` for a hidden argument.
- Hiding only concerns help text. A hidden argument is still parsed, converted, validated and passed to the callback exactly like a normal argument. Its required and optional status is unchanged.
- Other `Argument` behaviour, including the `TypeError` for `multiple`, is unchanged.
