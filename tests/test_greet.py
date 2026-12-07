import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from greet import greet


def test_greet_alice(capsys):
    greet("Alice")
    captured = capsys.readouterr()
    assert captured.out == "Hello, Alice!\n"


def test_greet_empty(capsys):
    greet("")
    captured = capsys.readouterr()
    assert captured.out == "Hello, !\n"