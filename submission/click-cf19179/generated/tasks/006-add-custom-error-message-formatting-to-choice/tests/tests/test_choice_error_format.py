import pytest

import click
from click.exceptions import BadParameter


def test_default_is_none():
    choice = click.Choice(["a", "b"])
    assert choice.error_message_format is None
    assert choice.get_invalid_choice_message("x", None) == "'x' is not one of 'a', 'b'."


def test_custom_format_placeholders():
    choice = click.Choice(
        ["red", "green"], error_message_format="bad {value}; use {choices}"
    )
    assert choice.get_invalid_choice_message("blue", None) == (
        "bad blue; use red, green"
    )


def test_positional_third_argument():
    choice = click.Choice(["a"], True, "nope {value}")
    assert choice.error_message_format == "nope {value}"


def test_escaped_braces_and_partial_placeholders():
    choice = click.Choice(["a", "b"], error_message_format="{{{value}}} only")
    assert choice.get_invalid_choice_message("z", None) == "{z} only"


def test_case_insensitive_choices_normalized():
    choice = click.Choice(
        ["Red", "Green"], case_sensitive=False, error_message_format="{choices}"
    )
    assert choice.get_invalid_choice_message("x", None) == "red, green"


def test_convert_raises_with_custom_message():
    choice = click.Choice(["a", "b"], error_message_format="{value} not in {choices}")
    with pytest.raises(BadParameter) as exc_info:
        choice.convert("c", None, None)
    assert exc_info.value.message == "c not in a, b"


def test_valid_value_still_converts():
    choice = click.Choice(["a", "b"], error_message_format="{value}")
    assert choice.convert("b", None, None) == "b"


def test_cli_output(runner):
    @click.command()
    @click.option(
        "--color",
        type=click.Choice(
            ["red", "blue"], error_message_format="{value} is bad, try {choices}"
        ),
    )
    def cli(color):
        click.echo(color)

    result = runner.invoke(cli, ["--color", "pink"])
    assert result.exit_code == 2
    assert "pink is bad, try red, blue" in result.output

    result = runner.invoke(cli, ["--color", "red"])
    assert result.exit_code == 0
    assert result.output == "red\n"


def test_info_dict_unchanged():
    choice = click.Choice(["a"], error_message_format="{value}")
    assert set(choice.to_info_dict()) == {
        "param_type",
        "name",
        "choices",
        "case_sensitive",
    }
