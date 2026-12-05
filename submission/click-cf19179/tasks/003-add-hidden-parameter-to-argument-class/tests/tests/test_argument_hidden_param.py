import click


def test_hidden_default_false():
    assert click.Argument(["name"]).hidden is False


def test_hidden_attribute_true():
    assert click.Argument(["name"], hidden=True).hidden is True


def test_hidden_argument_help_record_none(runner):
    arg = click.Argument(["name"], help="SECRETHELPTEXT", hidden=True)
    cmd = click.Command("cli", params=[arg])
    ctx = click.Context(cmd)
    assert arg.get_help_record(ctx) is None


def test_hidden_argument_not_in_help(runner):
    @click.command()
    @click.argument("name", hidden=True, help="SECRETHELPTEXT")
    @click.option("--flag", help="visible flag help")
    def cli(name, flag):
        pass

    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "SECRETHELPTEXT" not in result.output
    assert "visible flag help" in result.output


def test_hidden_argument_still_works(runner):
    @click.command()
    @click.argument("name", hidden=True)
    def cli(name):
        click.echo(f"hello {name}")

    result = runner.invoke(cli, ["bob"])
    assert result.exit_code == 0
    assert result.output == "hello bob\n"

    result = runner.invoke(cli, [])
    assert result.exit_code == 2


def test_only_the_hidden_argument_leaves_the_help_page(runner):
    @click.command()
    @click.argument("src", help="VISIBLEHELP")
    @click.argument("token", hidden=True, help="SECRETHELPTEXT")
    def cli(src, token):
        pass

    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "VISIBLEHELP" in result.output
    assert "SECRETHELPTEXT" not in result.output
    usage = result.output.splitlines()[0]
    assert "SRC" in usage and "TOKEN" in usage
