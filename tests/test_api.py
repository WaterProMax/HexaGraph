"""T-03 验收测试：M2 待办数据 API（src/api.js）。

通过 node 子进程真实调用 src/api.js 的 listTodos / createTodo /
updateTodoTitle / toggleTodo / removeTodo，并直接读取数据文件校验持久化结果。

覆盖：
  1. 空数据目录查询 -> 空列表
  2. 创建记录 -> 返回含稳定 id/title/done 的记录，并写入数据文件
  3. 空白标题（空串、纯空格、制表符换行）创建 -> 400，且不写入任何记录
  4. 改标题 -> 只更新目标记录，其他记录不变，持久化生效
  5. 改标题空白 -> 400；目标不存在 -> 404
  6. 切换状态 -> done 翻转并持久化；目标不存在 -> 404
  7. 删除 -> removed 为 true 且持久化数据中不再存在；目标不存在 -> 404
  8. 同一数据目录重新加载（模拟重启）得到操作后的真实结果

所有测试均使用 tempfile 创建的独立临时数据目录，绝不写入仓库默认 data/todos.json。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
API_PATH = REPO_ROOT / "src" / "api.js"

# node 侧脚本模板：调用 api.<method>(<args>, dataDir)，
# ApiError 转成 {status, message}，其余异常直接抛出。
NODE_SCRIPT_TEMPLATE = (
    "const api = require({api});"
    "let result;"
    "try {{ result = api.{method}({args}); }}"
    "catch (err) {{"
    "  if (err && err.name === 'ApiError') {{"
    "    result = {{ status: err.status, message: err.message }};"
    "  }} else {{ throw err; }}"
    "}}"
    "console.log(JSON.stringify(result));"
)


def run_node(script: str) -> object:
    """在 node 中执行脚本，脚本需 console.log(JSON.stringify(result))。"""
    completed = subprocess.run(
        ["node", "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"node 执行失败\nstdout={completed.stdout}\nstderr={completed.stderr}"
        )
    out = completed.stdout.strip()
    return json.loads(out) if out else None


def call_api(method: str, data_dir: Path, *args: object) -> object:
    """调用 api 方法；成功返回结果，ApiError 返回 {"status": n, "message": ...}。

    dataDir 始终作为最后一个实参传入，args 为业务参数（可为空）。
    """
    call_args = ", ".join([json.dumps(arg) for arg in args] + [json.dumps(str(data_dir))])
    script = NODE_SCRIPT_TEMPLATE.format(
        api=json.dumps(str(API_PATH)),
        method=method,
        args=call_args,
    )
    return run_node(script)


class ApiTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="todo-api-"))
        self.data_dir = self.tmp / "data"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def persisted(self) -> object:
        """直接读取数据文件，校验真实持久化结果。"""
        file_path = self.data_dir / "todos.json"
        if not file_path.exists():
            return []
        return json.loads(file_path.read_text(encoding="utf-8"))


class ListTodosTest(ApiTestBase):
    def test_empty_dir_returns_empty_list(self) -> None:
        self.assertEqual(call_api("listTodos", self.data_dir), [])

    def test_list_returns_persisted_records(self) -> None:
        call_api("createTodo", self.data_dir, "甲")
        call_api("createTodo", self.data_dir, "乙")
        todos = call_api("listTodos", self.data_dir)
        self.assertEqual([t["title"] for t in todos], ["甲", "乙"])
        self.assertEqual(todos, self.persisted())


class CreateTodoTest(ApiTestBase):
    def test_create_returns_record_and_persists(self) -> None:
        todo = call_api("createTodo", self.data_dir, "买牛奶")
        self.assertIsInstance(todo, dict)
        self.assertTrue(todo["id"])
        self.assertEqual(todo["title"], "买牛奶")
        self.assertIs(todo["done"], False)
        self.assertEqual(self.persisted(), [todo])

    def test_create_trims_title(self) -> None:
        todo = call_api("createTodo", self.data_dir, "  写代码  ")
        self.assertEqual(todo["title"], "写代码")
        self.assertEqual(self.persisted()[0]["title"], "写代码")

    def test_ids_are_stable_and_unique(self) -> None:
        first = call_api("createTodo", self.data_dir, "甲")
        second = call_api("createTodo", self.data_dir, "乙")
        self.assertNotEqual(first["id"], second["id"])
        # 重新加载后 id 不变
        todos = call_api("listTodos", self.data_dir)
        self.assertEqual([t["id"] for t in todos], [first["id"], second["id"]])

    def test_blank_titles_return_400_and_save_nothing(self) -> None:
        for blank in ["", "   ", "\t\n ", "\u3000"]:
            with self.subTest(title=blank):
                result = call_api("createTodo", self.data_dir, blank)
                self.assertEqual(result["status"], 400)
                self.assertEqual(self.persisted(), [])

    def test_missing_title_returns_400(self) -> None:
        result = call_api("createTodo", self.data_dir, None)
        self.assertEqual(result["status"], 400)
        self.assertEqual(self.persisted(), [])


class UpdateTodoTitleTest(ApiTestBase):
    def test_update_only_target_record(self) -> None:
        first = call_api("createTodo", self.data_dir, "甲")
        second = call_api("createTodo", self.data_dir, "乙")

        updated = call_api("updateTodoTitle", self.data_dir, first["id"], "甲改")
        self.assertEqual(updated["id"], first["id"])
        self.assertEqual(updated["title"], "甲改")
        self.assertIs(updated["done"], False)

        todos = call_api("listTodos", self.data_dir)
        self.assertEqual(
            todos,
            [
                {"id": first["id"], "title": "甲改", "done": False},
                {"id": second["id"], "title": "乙", "done": False},
            ],
        )
        self.assertEqual(todos, self.persisted())

    def test_update_blank_title_returns_400(self) -> None:
        todo = call_api("createTodo", self.data_dir, "甲")
        result = call_api("updateTodoTitle", self.data_dir, todo["id"], "   ")
        self.assertEqual(result["status"], 400)
        self.assertEqual(self.persisted()[0]["title"], "甲")

    def test_update_missing_id_returns_404(self) -> None:
        call_api("createTodo", self.data_dir, "甲")
        result = call_api("updateTodoTitle", self.data_dir, "no-such-id", "新标题")
        self.assertEqual(result["status"], 404)
        self.assertEqual(self.persisted()[0]["title"], "甲")


class ToggleTodoTest(ApiTestBase):
    def test_toggle_flips_done_and_persists(self) -> None:
        todo = call_api("createTodo", self.data_dir, "甲")
        toggled = call_api("toggleTodo", self.data_dir, todo["id"])
        self.assertIs(toggled["done"], True)
        self.assertEqual(self.persisted()[0]["done"], True)

        toggled_back = call_api("toggleTodo", self.data_dir, todo["id"])
        self.assertIs(toggled_back["done"], False)
        self.assertEqual(self.persisted()[0]["done"], False)

    def test_toggle_missing_id_returns_404(self) -> None:
        result = call_api("toggleTodo", self.data_dir, "no-such-id")
        self.assertEqual(result["status"], 404)


class RemoveTodoTest(ApiTestBase):
    def test_remove_returns_true_and_persists(self) -> None:
        first = call_api("createTodo", self.data_dir, "甲")
        second = call_api("createTodo", self.data_dir, "乙")

        removed = call_api("removeTodo", self.data_dir, second["id"])
        self.assertIs(removed, True)

        todos = call_api("listTodos", self.data_dir)
        self.assertEqual([t["id"] for t in todos], [first["id"]])
        self.assertEqual([t["id"] for t in self.persisted()], [first["id"]])

    def test_remove_missing_id_returns_404(self) -> None:
        call_api("createTodo", self.data_dir, "甲")
        result = call_api("removeTodo", self.data_dir, "no-such-id")
        self.assertEqual(result["status"], 404)
        self.assertEqual(len(self.persisted()), 1)


class RestartPersistenceTest(ApiTestBase):
    def test_operations_survive_reload(self) -> None:
        first = call_api("createTodo", self.data_dir, "甲")
        second = call_api("createTodo", self.data_dir, "乙")
        call_api("updateTodoTitle", self.data_dir, first["id"], "甲改")
        call_api("toggleTodo", self.data_dir, first["id"])
        call_api("removeTodo", self.data_dir, second["id"])

        # 同一数据目录重新加载（模拟重启）
        todos = call_api("listTodos", self.data_dir)
        self.assertEqual(
            todos,
            [{"id": first["id"], "title": "甲改", "done": True}],
        )


if __name__ == "__main__":
    unittest.main()
