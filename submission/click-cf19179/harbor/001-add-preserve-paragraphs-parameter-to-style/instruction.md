Add a new keyword parameter `preserve_paragraphs: bool = False` to `click.style` (in `src/click/termui.py`), placed after `reset`. Because `secho` forwards extra keyword arguments to `style`, it must accept the parameter too.

**Default (`False`)**: behaviour is unchanged. The whole text gets the style codes before it and, if `reset` is true, one reset-all code after it.

**When `True`**: a *paragraph break* is any run of two or more consecutive `"\n"` characters. The text is split at paragraph breaks and each paragraph is styled on its own.
- Each non-empty paragraph is output as the full set of style codes that `style` would normally emit before the text, then the paragraph text, then the reset-all code (`"\033[0m"`) only if `reset` is true.
- Every paragraph break is copied through exactly as it appears in the input (the same number of newlines). It is never wrapped in style or reset codes.
- A single `"\n"` inside a paragraph is not a paragraph break, so it stays inside the styled segment.
- A paragraph break at the very start or end of the text is also copied through unstyled. No empty styled segment is emitted next to it.
- For an empty string, the result is the same as with `preserve_paragraphs=False`.
- A non-string `text` is converted with `str` first, as before.
- If no style options are given, each paragraph still gets a reset-all code when `reset=True`, as the default behaviour does for the whole text.
- With `reset=False`, no reset codes are emitted. Each paragraph still gets its own style prefix.

Example: `style("a\n\nb", fg="red", preserve_paragraphs=True)` returns `"\033[31ma\033[0m\n\n\033[31mb\033[0m"`.

Document the parameter in the docstring, including a `versionchanged` note.
