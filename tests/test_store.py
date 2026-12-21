"""T-02 验收测试：M3 文件持久化存储（src/store.js）。

通过 node 子进程真实调用 src/store.js 的 loadTodos / saveTodos，
覆盖：
  1. 空目录加载 -> 空列表，且不创建文件
  2. 首次写入创建 data/todos.json 并可读回
  3. 同一 dataDir 重载（模拟重启）得到相同记录
  4. 空文件按空列表启动
  5. 覆盖写入后重载得到最新内容
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STORE_PATH = REPO_ROOT / "src" / "store.js"


def run_store(script: str) -> object:
    """在 node 中执行脚本，脚本需 console.log(JSON.stringify(result))。"""
    completed = subprocess.run(
        ["node", "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if completed.returncode != 0:
        raise AssertionError(
            "node 执行失败\nstdout=%s\nstderr=%s"
            % (completed.stdout, completed.stderr)
        )
    out = completed.stdout.strip()
    return json.loads(out) if out else None


def call_store(method: str, data_dir: Path, todos: object = None) -> object:
    """调用 store 的 loadTodos / saveTodos 并返回 JSON 结果。"""
    store_literal = json.dumps(str(STORE_PATH))
    dir_literal = json.dumps(str(data_dir))
    if method == "loadTodos":
        call = "store.loadTodos(%s)" % dir_literal
    else:
        call = "store.saveTodos(%s, %s)" % (dir_literal, json.dumps(todos))
    script = (
        "const store = require(%s);"
        "const result = %s;"
        "console.log(JSON.stringify(result));" % (store_literal, call)
    )
    return run_store(script)


class StorePersistenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="todo-store-"))
        self.data_dir = self.tmp / "data"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_load_from_empty_dir_returns_empty_list(self) -> None:
        self.assertFalse(self.data_dir.exists())
        self.assertEqual(call_store("loadTodos", self.data_dir), [])
        # 只读加载不应创建目录或文件
        self.assertFalse((self.data_dir / "todos.json").exists())

    def test_first_save_creates_file(self) -> None:
        todos = [{"id": "1", "title": "写代码", "done": False}]
        saved = call_store("saveTodos", self.data_dir, todos)
        self.assertEqual(saved, todos)

        file_path = self.data_dir / "todos.json"
        self.assertTrue(file_path.is_file(), "首次写入应创建 data/todos.json")
        self.assertEqual(json.loads(file_path.read_text(encoding="utf-8")), todos)

    def test_reload_same_dir_returns_saved_todos(self) -> None:
        todos = [
            {"id": "a", "title": "买牛奶", "done": False},
            {"id": "b", "title": "遛狗", "done": True},
        ]
        call_store("saveTodos", self.data_dir, todos)
        # 同一目录重新加载（模拟重启）
        self.assertEqual(call_store("loadTodos", self.data_dir), todos)

    def test_empty_file_loads_as_empty_list(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "todos.json").write_text("", encoding="utf-8")
        self.assertEqual(call_store("loadTodos", self.data_dir), [])

    def test_overwrite_then_reload(self) -> None:
        call_store("saveTodos", self.data_dir, [{"id": "1", "title": "旧", "done": False}])
        updated = [{"id": "1", "title": "新", "done": True}]
        call_store("saveTodos", self.data_dir, updated)
        self.assertEqual(call_store("loadTodos", self.data_dir), updated)

    def test_save_empty_list_then_reload(self) -> None:
        call_store("saveTodos", self.data_dir, [{"id": "1", "title": "x", "done": False}])
        call_store("saveTodos", self.data_dir, [])
        self.assertEqual(call_store("loadTodos", self.data_dir), [])


if __name__ == "__main__":
    unittest.main()
