import click
from click.testing import CliRunner


def _make(**kwargs):
    @click.command()
    @click.option("--count", type=int, **kwargs)
    def cli(count):
        click.echo(f"count={count}")

    return cli


def test_default_shown_on_error():
    cli = _make(default=5, show_default_on_error=True)
    result = CliRunner().invoke(cli, ["--count", "abc"])
    assert result.exit_code == 2
    assert "is not a valid integer" in result.output
    assert result.output.count("(default: 5)") == 1


def test_not_shown_by_default():
    cli = _make(default=5)
    result = CliRunner().invoke(cli, ["--count", "abc"])
    assert result.exit_code == 2
    assert "(default:" not in result.output


def test_no_default_no_suffix():
    cli = _make(show_default_on_error=True)
    result = CliRunner().invoke(cli, ["--count", "abc"])
    assert result.exit_code == 2
    assert "(default:" not in result.output


def test_valid_value_unaffected():
    cli = _make(default=5, show_default_on_error=True)
    result = CliRunner().invoke(cli, ["--count", "7"])
    assert result.exit_code == 0
    assert "count=7" in result.output


def test_attribute_stored():
    assert click.Option(["--a"], show_default_on_error=True).show_default_on_error
    assert click.Option(["--a"]).show_default_on_error is False
