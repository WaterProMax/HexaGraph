"""T-01 脚手架测试：验证 M1 存储接口桩（C1–C5）与启动参数装配。"""

from __future__ import annotations

import pytest

from src.app import AppConfig, create_app, parse_args
from src.store import (
    NotFoundError,
    StoreError,
    TodoStore,
    ValidationError,
    create_store,
)


def test_store_uses_given_data_dir(tmp_path):
    store = TodoStore(tmp_path)
    assert store.data_dir == tmp_path


def test_create_store_defaults_to_cwd_data(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    store = create_store()
    assert store.data_dir == tmp_path / "data"


def test_create_store_accepts_explicit_dir(tmp_path):
    store = create_store(tmp_path / "custom")
    assert store.data_dir == tmp_path / "custom"


def test_error_types_are_store_errors():
    assert issubclass(ValidationError, StoreError)
    assert issubclass(NotFoundError, StoreError)


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.list_todos(),
        lambda s: s.add_todo("买牛奶"),
        lambda s: s.update_title("id-1", "新标题"),
        lambda s: s.set_done("id-1", True),
        lambda s: s.delete_todo("id-1"),
    ],
)
def test_interface_stubs_are_not_implemented(tmp_path, call):
    store = TodoStore(tmp_path)
    with pytest.raises(NotImplementedError):
        call(store)


def test_parse_args_reads_data_dir():
    config = parse_args(["--data-dir", "/tmp/todo-data"])
    assert isinstance(config, AppConfig)
    assert str(config.data_dir) == "/tmp/todo-data"


def test_parse_args_defaults_to_cwd_data(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config = parse_args([])
    assert config.data_dir == tmp_path / "data"


def test_create_app_wires_store_with_config_dir(tmp_path):
    config = AppConfig(tmp_path / "store")
    store = create_app(config)
    assert isinstance(store, TodoStore)
    assert store.data_dir == tmp_path / "store"
