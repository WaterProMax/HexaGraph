"""Tests for src/greet.py."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import greet as greet_module


def test_greet_output(capsys):
    greet_module.greet("World")
    captured = capsys.readouterr()
    assert captured.out == "Hello, World!\n"


def test_import_has_no_output(capsys):
    captured = capsys.readouterr()
    assert captured.out == ""
    assert callable(greet_module.greet)