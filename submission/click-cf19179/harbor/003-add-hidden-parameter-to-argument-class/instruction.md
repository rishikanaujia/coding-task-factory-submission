Add a `hidden` keyword parameter to the `click.Argument` constructor (in `src/click/core.py`), mirroring `hidden` on `click.Option`.

Behaviour:

- Signature: `Argument(param_decls, required=None, help=None, hidden=False, **attrs)`. `hidden` is a bool and defaults to `False`. With the default, nothing about existing behaviour changes.
- The value is exposed as the instance attribute `hidden` (`False` by default, `True` when requested).
- The `@click.argument(...)` decorator accepts `hidden=True` and passes it through to `Argument`.
- When `hidden=True`, the argument's `get_help_record(ctx)` returns `None`, and the argument gets no row in the help page's list of positional arguments. A `help` string given to a hidden argument must not appear anywhere in the `--help` output.
- A hidden argument still appears in the usage line, because it must still be given.
- Help pages must keep working when a command mixes hidden and visible arguments: the visible ones are listed with their help as before, and only the hidden ones are left out.
- Hiding only concerns help text. A hidden argument is still parsed, converted, validated and passed to the callback exactly like a normal argument. Its required and optional status is unchanged.
- Other `Argument` behaviour, including the `TypeError` for `multiple`, is unchanged.
