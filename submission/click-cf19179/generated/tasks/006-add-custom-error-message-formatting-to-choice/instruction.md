Add an optional `error_message_format` parameter to `click.Choice` (in `src/click/types.py`) to customize the error message shown when an invalid choice is given.

Signature: `Choice(choices, case_sensitive=True, error_message_format=None)`. The new parameter is the third parameter, a `str | None`, and the default is `None`. The value is also stored on the instance as the attribute `error_message_format`.

Behaviour:
- When `error_message_format` is `None`, behaviour is unchanged and the existing default invalid-choice message is used.
- When it is a string, it is a `str.format`-style template. `Choice.get_invalid_choice_message(value, ctx)` returns the template formatted with two named placeholders:
  - `{value}` is replaced with the invalid value as given, converted with `str()` and with no added quotes.
  - `{choices}` is replaced with the valid choices in their normalized form (the same strings the command line accepts, so casefolded if `case_sensitive=False`, and after any `token_normalize_func`). They are joined with `", "`, in their original order, with no quotes.
- Literal braces can be written as `{{` and `}}`. The template does not have to use both placeholders, and it may use either one more than once.
- The returned message is used as the message of the `BadParameter` error that `convert` raises for an invalid value. The error therefore appears on the command line as `Error: Invalid value for '--opt': <custom message>`.
- An empty-string template is used as given. It is not treated as `None`.
- Valid values convert exactly as before. `to_info_dict()` output is unchanged and gets no new key.
