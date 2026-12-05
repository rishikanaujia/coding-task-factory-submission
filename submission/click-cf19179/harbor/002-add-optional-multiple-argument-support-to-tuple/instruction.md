Add an optional `multiple` argument to the `click.types.Tuple` type.

## Signature

`Tuple(types, multiple=False)`. `multiple` is a boolean, defaults to `False`, and is stored on the instance as the attribute `multiple`. Passing it positionally as the second argument or as a keyword must both work.

## Behaviour

- **`multiple=False` (default):** nothing changes. `convert` takes one sequence with exactly one item per entry in `types`. It returns a tuple of the converted items. A wrong length raises `BadParameter` with the existing message.
- **`multiple=True`:**
  - `convert(value, param, ctx)` takes an iterable of sequences.
  - Each inner sequence is checked and converted against the same `types` pattern, exactly as in the non-multiple case.
  - The result is a tuple of tuples, in the original order. For example, `Tuple([int, str], multiple=True)` converting `[("1", "a"), ("2", "b")]` returns `((1, "a"), (2, "b"))`.
  - An empty iterable returns `()`.
  - If any inner sequence has the wrong length, `convert` raises `click.BadParameter`. It uses the same "values are required" message as the non-multiple case, computed from that inner sequence.
  - If any item fails its own type's conversion, `convert` raises `click.BadParameter`.
- **Unchanged in both modes:** `arity` is still `len(types)`, `name` is unchanged, and `to_info_dict()` returns exactly the same keys as before. Existing callers of `Tuple` and `convert_type` are unaffected.
