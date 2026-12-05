import click


def test_default_unchanged():
    assert click.style("a\n\nb", fg="red") == "\033[31ma\n\nb\033[0m"
    assert (
        click.style("a\n\nb", fg="red", preserve_paragraphs=False)
        == "\033[31ma\n\nb\033[0m"
    )


def test_paragraphs_styled_separately():
    assert (
        click.style("a\n\nb", fg="red", preserve_paragraphs=True)
        == "\033[31ma\033[0m\n\n\033[31mb\033[0m"
    )


def test_single_newline_stays_inside():
    assert (
        click.style("a\nb", fg="red", preserve_paragraphs=True)
        == "\033[31ma\nb\033[0m"
    )


def test_long_break_preserved_verbatim():
    assert (
        click.style("a\n\n\n\nb", fg="red", preserve_paragraphs=True)
        == "\033[31ma\033[0m\n\n\n\n\033[31mb\033[0m"
    )


def test_no_reset():
    assert (
        click.style("a\n\nb", fg="red", reset=False, preserve_paragraphs=True)
        == "\033[31ma\n\n\033[31mb"
    )


def test_leading_and_trailing_breaks():
    assert (
        click.style("\n\na\n\n", fg="red", preserve_paragraphs=True)
        == "\n\n\033[31ma\033[0m\n\n"
    )


def test_empty_and_non_str():
    assert click.style("", fg="red", preserve_paragraphs=True) == "\033[31m\033[0m"
    assert (
        click.style(12, fg="red", preserve_paragraphs=True) == "\033[31m12\033[0m"
    )


def test_unstyled_paragraphs():
    assert (
        click.style("a\n\nb", preserve_paragraphs=True)
        == "a\033[0m\n\nb\033[0m"
    )


def test_secho_forwards(runner):
    @click.command()
    def cli():
        click.secho("a\n\nb", fg="red", preserve_paragraphs=True)

    result = runner.invoke(cli, color=True)
    assert result.output == "\033[31ma\033[0m\n\n\033[31mb\033[0m\n"
