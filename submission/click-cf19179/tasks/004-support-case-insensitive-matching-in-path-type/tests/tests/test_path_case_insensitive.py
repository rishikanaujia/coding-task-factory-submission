import os
import pathlib

import pytest

import click


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def test_default_is_false():
    assert click.Path().case_insensitive is False
    assert click.Path(case_insensitive=True).case_insensitive is True


def test_default_leaves_value_unchanged(tmp_path):
    (tmp_path / "Data.TXT").write_text("x")
    assert click.Path().convert("data.txt", None, None) == "data.txt"


def test_info_dict_unchanged():
    assert "case_insensitive" not in click.Path(case_insensitive=True).to_info_dict()


def test_matches_file_with_different_case(tmp_path):
    (tmp_path / "Data.TXT").write_text("x")
    p = click.Path(exists=True, case_insensitive=True)
    assert p.convert("data.txt", None, None) == "Data.TXT"
    assert p.convert("Data.TXT", None, None) == "Data.TXT"


def test_matches_nested_components(tmp_path):
    (tmp_path / "Sub").mkdir()
    (tmp_path / "Sub" / "Inner.txt").write_text("x")
    p = click.Path(exists=True, case_insensitive=True)
    assert p.convert("sub/inner.TXT", None, None) == os.path.join("Sub", "Inner.txt")


def test_missing_still_fails():
    p = click.Path(exists=True, case_insensitive=True)
    with pytest.raises(click.BadParameter, match="does not exist"):
        p.convert("nothing.txt", None, None)


def test_missing_without_exists_returned_unchanged():
    p = click.Path(case_insensitive=True)
    assert p.convert("nothing.txt", None, None) == "nothing.txt"


def test_file_okay_false_checked(tmp_path):
    (tmp_path / "Data.TXT").write_text("x")
    p = click.Path(exists=True, file_okay=False, case_insensitive=True)
    with pytest.raises(click.BadParameter, match="is a file"):
        p.convert("data.txt", None, None)


def test_dir_okay_false_checked(tmp_path):
    (tmp_path / "MyDir").mkdir()
    p = click.Path(exists=True, dir_okay=False, case_insensitive=True)
    with pytest.raises(click.BadParameter, match="is a directory"):
        p.convert("mydir", None, None)


def test_path_type(tmp_path):
    (tmp_path / "Data.TXT").write_text("x")
    p = click.Path(exists=True, case_insensitive=True, path_type=pathlib.Path)
    rv = p.convert("DATA.txt", None, None)
    assert isinstance(rv, pathlib.Path)
    assert str(rv) == "Data.TXT"


def test_bytes_input(tmp_path):
    (tmp_path / "Data.TXT").write_text("x")
    p = click.Path(exists=True, case_insensitive=True)
    assert p.convert(b"data.txt", None, None) == b"Data.TXT"


def test_dash_allowed():
    p = click.Path(allow_dash=True, exists=True, case_insensitive=True)
    assert p.convert("-", None, None) == "-"
