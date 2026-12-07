"""Tests for src/greet.py."""

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from greet import greet  # noqa: E402


def test_greet_world(capsys):
    greet("World")
    captured = capsys.readouterr()
    assert captured.out == "Hello, World!\n"


def test_greet_empty_name(capsys):
    greet("")
    captured = capsys.readouterr()
    assert captured.out == "Hello, !\n"


def test_greet_name_with_space(capsys):
    greet("Ada Lovelace")
    captured = capsys.readouterr()
    assert captured.out == "Hello, Ada Lovelace!\n"


def test_greet_non_ascii_name(capsys):
    greet("张三")
    captured = capsys.readouterr()
    assert captured.out == "Hello, 张三!\n"


def test_import_has_no_side_effects(capsys):
    assert callable(greet)
    captured = capsys.readouterr()
    assert captured.out == ""