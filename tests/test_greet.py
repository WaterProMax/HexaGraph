import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from greet import greet


def test_greet_is_importable():
    """导入自检：greet 可被导入且为可调用对象。"""
    assert callable(greet)


def test_greet_alice(capsys):
    greet("Alice")
    captured = capsys.readouterr()
    assert captured.out == "Hello, Alice!\n"


def test_greet_empty(capsys):
    greet("")
    captured = capsys.readouterr()
    assert captured.out == "Hello, !\n"