Add a `case_insensitive` option to `click.Path` (in `src/click/types.py`).

**Signature.** `Path.__init__` gains a keyword parameter `case_insensitive: bool = False`, added after the existing parameters (after `executable`). The value is stored on the instance as the attribute `case_insensitive`. Do not add it to `to_info_dict()`. The output of `to_info_dict()` must stay exactly as it is today.

**Default behaviour.** With `case_insensitive=False`, behaviour is unchanged.

**Behaviour when `case_insensitive=True`.** In `convert`, unless the value is the allowed dash, the path is first corrected to the on-disk spelling. This happens before `resolve_path` handling, the existence check, and the file, directory, readable, writable and executable checks.

- Split the path into components. Walk them from left to right, listing the directory reached so far. The starting directory is the current directory for relative paths, or the root for absolute paths.
- For each component, if an entry with exactly that name exists, use it. Otherwise, if entries exist whose names are equal ignoring case (compare with `str.casefold`), use one of them. If several differ only in case, pick the first in sorted order.
- Empty components, `.` and `..` are kept as they are.
- If a directory cannot be listed, or no entry matches a component, keep that component and all remaining ones unchanged and stop correcting.
- The corrected path is what the rest of `convert` validates and returns. For example, with a file `Data.TXT` in the current directory, `Path(exists=True, case_insensitive=True).convert("data.txt", None, None)` returns `"Data.TXT"`. Likewise `"sub/inner.TXT"` resolves to `"Sub/Inner.txt"` if the on-disk names are `Sub` and `Inner.txt`.
- The result is returned in the same form as the input (`str` input gives `str`, `bytes` input gives `bytes`). `path_type` coercion is then applied as usual, so `path_type=pathlib.Path` yields a `pathlib.Path` with the corrected spelling.
- If nothing matches, the value is processed unchanged. With `exists=True` the usual "does not exist" `BadParameter` is raised. With `exists=False` the original value is returned.
- Checks such as `file_okay=False` and `dir_okay=False` apply to the matched entry and fail as usual.

Document the parameter in the `Path` docstring with a versionchanged note.
