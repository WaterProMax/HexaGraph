"""T-05 验收测试：端到端持久化与重启恢复（真实服务进程 + 独立数据目录）。

以真实 `node server.js` 子进程与 tempfile 创建的独立数据目录，通过真实 HTTP
请求验证完整用户流程：

  1. 增：POST /api/todos 创建「甲」「乙」，返回 201 且数据文件真实落盘
  2. 改：PATCH /api/todos/:id 把「甲」改为「甲改」，只影响目标记录
  3. 切：POST /api/todos/:id/toggle 把「甲改」标记为已完成
  4. 删：DELETE /api/todos/:id 删除「乙」
  5. 刷新读取：再次 GET /api/todos 得到与数据文件一致的结果
  6. 停服重启：结束进程后用同一数据目录重新启动服务，
     GET /api/todos 仅剩「甲改」且 done 为 true（F6 核心断言）
  7. 重启后仍可继续增改切删，且再次重启后结果依旧一致

所有断言都基于真实持久化结果（HTTP 响应 + 直接读取 <dataDir>/todos.json），
绝不写入仓库默认 data/todos.json。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_PATH = REPO_ROOT / "server.js"


def free_port() -> int:
    """获取一个空闲端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_port(port: int, timeout: float = 15.0) -> None:
    """轮询等待端口可连接。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"等待端口 {port} 就绪超时")


def wait_for_port_closed(port: int, timeout: float = 15.0) -> None:
    """轮询等待端口不再可连接（确认服务已真正停止）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"等待端口 {port} 关闭超时")


def http_request(
    port: int, method: str, path: str, payload: object = None
) -> tuple[int, object]:
    """发起一次真实 HTTP 请求，返回 (状态码, 解析后的 JSON 体)。"""
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            body = res.read().decode("utf-8")
            return res.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8")
        return err.code, (json.loads(body) if body else None)


class ServerProcess:
    """真实 server.js 子进程，使用指定数据目录与端口。"""

    def __init__(self, data_dir: Path, port: int) -> None:
        self.data_dir = data_dir
        self.port = port
        self.child: subprocess.Popen | None = None

    def start(self) -> ServerProcess:
        self.child = subprocess.Popen(
            ["node", str(SERVER_PATH)],
            cwd=str(REPO_ROOT),
            env={
                **dict(os.environ),
                "HOST": "127.0.0.1",
                "PORT": str(self.port),
                "DATA_DIR": str(self.data_dir),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        wait_for_port(self.port)
        return self

    def stop(self) -> None:
        """停止服务并确认端口已释放（模拟真实停服）。"""
        if self.child is None:
            return
        if self.child.poll() is None:
            self.child.kill()
        self.child.communicate(timeout=15)
        self.child = None
        wait_for_port_closed(self.port)

    # --- HTTP 便捷方法 -----------------------------------------------------
    def get_todos(self) -> list:
        status, body = http_request(self.port, "GET", "/api/todos")
        assert status == 200, f"GET /api/todos 期望 200，实际 {status}：{body}"
        assert isinstance(body, dict) and isinstance(body.get("todos"), list), body
        return body["todos"]

    def create(self, title: str) -> dict:
        status, body = http_request(self.port, "POST", "/api/todos", {"title": title})
        assert status == 201, f"POST /api/todos 期望 201，实际 {status}：{body}"
        return body["todo"]

    def update(self, todo_id: str, title: str) -> dict:
        status, body = http_request(
            self.port, "PATCH", f"/api/todos/{todo_id}", {"title": title}
        )
        assert status == 200, f"PATCH /api/todos/{todo_id} 期望 200，实际 {status}：{body}"
        return body["todo"]

    def toggle(self, todo_id: str) -> dict:
        status, body = http_request(
            self.port, "POST", f"/api/todos/{todo_id}/toggle"
        )
        assert status == 200, f"toggle 期望 200，实际 {status}：{body}"
        return body["todo"]

    def remove(self, todo_id: str) -> bool:
        status, body = http_request(self.port, "DELETE", f"/api/todos/{todo_id}")
        assert status == 200, f"DELETE 期望 200，实际 {status}：{body}"
        return body["removed"]


class E2EBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="todo-e2e-"))
        self.data_dir = self.tmp / "data"
        self.port = free_port()
        self.servers: list[ServerProcess] = []

    def tearDown(self) -> None:
        for server in self.servers:
            server.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start_server(self) -> ServerProcess:
        """用同一数据目录启动（或重启）真实服务进程。"""
        server = ServerProcess(self.data_dir, self.port).start()
        self.servers.append(server)
        return server

    def persisted(self) -> list:
        """直接读取数据文件，校验真实持久化结果。"""
        file_path = self.data_dir / "todos.json"
        if not file_path.exists():
            return []
        return json.loads(file_path.read_text(encoding="utf-8"))


class FullLifecycleTest(E2EBase):
    """增改切删 + 刷新读取 + 停服重启恢复。"""

    def test_crud_refresh_and_restart_keeps_only_modified_done_todo(self) -> None:
        server = self.start_server()

        # 初始为空
        self.assertEqual(server.get_todos(), [])

        # 增：创建「甲」「乙」
        first = server.create("甲")
        second = server.create("乙")
        self.assertEqual(first["title"], "甲")
        self.assertIs(first["done"], False)
        self.assertEqual(second["title"], "乙")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual([t["title"] for t in self.persisted()], ["甲", "乙"])

        # 改：把「甲」改为「甲改」，只影响目标记录
        updated = server.update(first["id"], "甲改")
        self.assertEqual(updated["id"], first["id"])
        self.assertEqual(updated["title"], "甲改")
        self.assertIs(updated["done"], False)

        # 切：把「甲改」标记为已完成
        toggled = server.toggle(first["id"])
        self.assertEqual(toggled["id"], first["id"])
        self.assertIs(toggled["done"], True)

        # 删：删除「乙」
        self.assertIs(server.remove(second["id"]), True)

        # 刷新读取：再次 GET 得到与数据文件一致的真实结果
        refreshed = server.get_todos()
        self.assertEqual(
            refreshed, [{"id": first["id"], "title": "甲改", "done": True}]
        )
        self.assertEqual(refreshed, self.persisted())

        # 停服：数据文件真实存在且内容为操作后的结果
        server.stop()
        self.assertTrue(
            (self.data_dir / "todos.json").is_file(),
            "操作后数据文件应真实存在",
        )
        self.assertEqual(
            self.persisted(), [{"id": first["id"], "title": "甲改", "done": True}]
        )

        # 同目录重启
        restarted = self.start_server()
        after_restart = restarted.get_todos()
        self.assertEqual(
            after_restart,
            [{"id": first["id"], "title": "甲改", "done": True}],
            f"重启后应仅剩「甲改」且已完成，实际：{after_restart}",
        )
        self.assertEqual([t["title"] for t in after_restart], ["甲改"])
        self.assertIs(after_restart[0]["done"], True)
        self.assertEqual(after_restart, self.persisted())

    def test_restart_twice_keeps_state_stable(self) -> None:
        server = self.start_server()
        first = server.create("甲")
        second = server.create("乙")
        server.update(first["id"], "甲改")
        server.toggle(first["id"])
        server.remove(second["id"])
        server.stop()

        # 第一次重启：结果正确
        server = self.start_server()
        self.assertEqual(
            server.get_todos(), [{"id": first["id"], "title": "甲改", "done": True}]
        )
        server.stop()

        # 第二次重启：结果依旧一致（持久化稳定，不重复写入/丢失）
        server = self.start_server()
        self.assertEqual(
            server.get_todos(), [{"id": first["id"], "title": "甲改", "done": True}]
        )
        self.assertEqual(
            self.persisted(), [{"id": first["id"], "title": "甲改", "done": True}]
        )

    def test_operations_after_restart_are_persisted(self) -> None:
        server = self.start_server()
        first = server.create("甲")
        server.update(first["id"], "甲改")
        server.toggle(first["id"])
        server.stop()

        # 重启后继续操作：新增「丙」、把「甲改」改回未完成、删除「丙」
        server = self.start_server()
        third = server.create("丙")
        self.assertEqual(
            [t["title"] for t in server.get_todos()], ["甲改", "丙"]
        )
        server.toggle(first["id"])
        self.assertIs(server.get_todos()[0]["done"], False)
        server.remove(third["id"])
        self.assertEqual(
            server.get_todos(), [{"id": first["id"], "title": "甲改", "done": False}]
        )
        server.stop()

        # 再次重启，验证重启后的操作同样落盘
        server = self.start_server()
        self.assertEqual(
            server.get_todos(), [{"id": first["id"], "title": "甲改", "done": False}]
        )
        self.assertEqual(
            self.persisted(), [{"id": first["id"], "title": "甲改", "done": False}]
        )

    def test_restart_with_empty_data_dir_starts_empty(self) -> None:
        server = self.start_server()
        self.assertEqual(server.get_todos(), [])
        server.stop()

        restarted = self.start_server()
        self.assertEqual(restarted.get_todos(), [])

    def test_health_ok_after_restart(self) -> None:
        server = self.start_server()
        server.create("甲")
        server.stop()

        restarted = self.start_server()
        status, body = http_request(restarted.port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual([t["title"] for t in restarted.get_todos()], ["甲"])


if __name__ == "__main__":
    unittest.main()
