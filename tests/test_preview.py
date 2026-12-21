"""T-07 验收测试：预览实例数据隔离（F7 / C9）。

以真实 `node src/preview.js` 子进程 + 真实 `node server.js` 子进程 + 真实 HTTP
请求 + 真实文件读写验证预览隔离，不使用模块加载或纯函数返回值自证。

覆盖：
  1. 预览默认使用独立数据目录（<repo>/data-preview）与独立端口（3100），
     与验收默认目录 <repo>/data、默认端口 3000 不同；C9 的 isolated 为 true
  2. 预览写入不影响验收数据：验收数据文件在预览写入前后逐字节一致，
     且预览看不到验收记录、验收看不到预览记录
  3. 预览重启后记录保留：停服后用同一预览数据目录重启，记录仍在，
     且验收数据依旧未被改动
  4. 预览与验收服务同时运行、数据互不连接（各自数据文件分别落盘）
  5. 预览拒绝使用验收数据目录 / 验收端口（隔离约束不可被绕过）

所有测试都使用 tempfile 创建的独立临时目录，绝不写入仓库默认 data/ 或 data-preview/。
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
PREVIEW_PATH = REPO_ROOT / "src" / "preview.js"
SERVER_PATH = REPO_ROOT / "server.js"

# 验收/正式默认值（来自 src/store.js 与 server.js）
ACCEPTANCE_DATA_DIR = REPO_ROOT / "data"
ACCEPTANCE_PORT = 3000
# 预览默认值（来自 src/preview.js）
DEFAULT_PREVIEW_DATA_DIR = REPO_ROOT / "data-preview"
DEFAULT_PREVIEW_PORT = 3100


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def free_port() -> int:
    """获取一个当前空闲的端口。"""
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


def read_data_file(data_dir: Path) -> str | None:
    """读取 <dataDir>/todos.json 原始内容，不存在返回 None。"""
    file_path = data_dir / "todos.json"
    if not file_path.exists():
        return None
    return file_path.read_text(encoding="utf-8")


def titles_of(data_dir: Path) -> list[str]:
    """读取数据文件中记录的标题列表（不存在视为空）。"""
    raw = read_data_file(data_dir)
    if raw is None or raw.strip() == "":
        return []
    return [item["title"] for item in json.loads(raw)]


class NodeProcess:
    """真实 node 子进程（预览或验收服务），使用指定数据目录与端口。"""

    def __init__(self, script: Path, data_dir: Path, port: int, env_key: str) -> None:
        self.script = script
        self.data_dir = data_dir
        self.port = port
        self.env_key = env_key
        self.child: subprocess.Popen | None = None

    def start(self) -> "NodeProcess":
        env = {
            **dict(os.environ),
            "HOST": "127.0.0.1",
            "PORT": str(self.port),
            "DATA_DIR": str(self.data_dir),
            "PREVIEW_DATA_DIR": str(self.data_dir),
            "PREVIEW_PORT": str(self.port),
        }
        self.child = subprocess.Popen(
            ["node", str(self.script)],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        wait_for_port(self.port)
        return self

    def stop(self) -> None:
        """停止进程并确认端口已释放（模拟真实停服）。"""
        if self.child is None:
            return
        if self.child.poll() is None:
            self.child.kill()
        self.child.communicate(timeout=15)
        self.child = None
        wait_for_port_closed(self.port)

    # --- HTTP 便捷方法 ---------------------------------------------------
    def get_todos(self) -> list:
        status, body = http_request(self.port, "GET", "/api/todos")
        assert status == 200, f"GET /api/todos 期望 200，实际 {status}：{body}"
        assert isinstance(body, dict) and isinstance(body.get("todos"), list), body
        return body["todos"]

    def create(self, title: str) -> dict:
        status, body = http_request(self.port, "POST", "/api/todos", {"title": title})
        assert status == 201, f"POST /api/todos 期望 201，实际 {status}：{body}"
        return body["todo"]

    def health(self) -> dict:
        status, body = http_request(self.port, "GET", "/health")
        assert status == 200, f"GET /health 期望 200，实际 {status}：{body}"
        return body


class PreviewProcess(NodeProcess):
    """真实预览实例（src/preview.js）。"""

    def __init__(self, data_dir: Path, port: int) -> None:
        super().__init__(PREVIEW_PATH, data_dir, port, "PREVIEW_DATA_DIR")


class AcceptanceProcess(NodeProcess):
    """真实验收/正式服务（server.js）。"""

    def __init__(self, data_dir: Path, port: int) -> None:
        super().__init__(SERVER_PATH, data_dir, port, "DATA_DIR")


class PreviewTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="todo-preview-"))
        self.preview_dir = self.tmp / "data-preview"
        self.acceptance_dir = self.tmp / "data"
        self.preview_dir.mkdir(parents=True, exist_ok=True)
        self.acceptance_dir.mkdir(parents=True, exist_ok=True)
        self.preview_port = free_port()
        self.acceptance_port = free_port()
        self.processes: list[NodeProcess] = []

    def tearDown(self) -> None:
        for proc in self.processes:
            proc.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start_preview(self) -> PreviewProcess:
        proc = PreviewProcess(self.preview_dir, self.preview_port).start()
        self.processes.append(proc)
        return proc

    def start_acceptance(self) -> AcceptanceProcess:
        proc = AcceptanceProcess(self.acceptance_dir, self.acceptance_port).start()
        self.processes.append(proc)
        return proc

    def seed_acceptance(self) -> str:
        """写入验收数据并返回其原始内容，用于前后逐字节比对。"""
        seed = [{"id": "acceptance-1", "title": "验收记录", "done": False}]
        (self.acceptance_dir / "todos.json").write_text(
            json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        content = read_data_file(self.acceptance_dir)
        assert content is not None
        return content


# --------------------------------------------------------------------------
# 1. 默认配置隔离（C9：dataDir 独立、isolated 为 true）
# --------------------------------------------------------------------------
class DefaultIsolationTest(unittest.TestCase):
    """预览默认数据目录/端口与验收默认值不同，且 C9 的 isolated 为 true。"""

    def test_default_preview_dir_and_port_differ_from_acceptance(self) -> None:
        self.assertNotEqual(
            DEFAULT_PREVIEW_DATA_DIR.resolve(),
            ACCEPTANCE_DATA_DIR.resolve(),
            "预览默认数据目录必须与验收默认数据目录不同",
        )
        self.assertNotEqual(
            DEFAULT_PREVIEW_PORT, ACCEPTANCE_PORT, "预览默认端口必须与验收默认端口不同"
        )

    def test_resolve_preview_options_reports_isolated(self) -> None:
        """真实调用 src/preview.js 的 resolvePreviewOptions，校验 C9 输出。"""
        script = (
            "const preview = require(" + json.dumps(str(PREVIEW_PATH)) + ");"
            "const cfg = preview.resolvePreviewOptions({ env: {} });"
            "console.log(JSON.stringify(cfg));"
        )
        completed = subprocess.run(
            ["node", "-e", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"resolvePreviewOptions 执行失败：{completed.stderr}",
        )
        cfg = json.loads(completed.stdout.strip())
        self.assertIs(cfg["isolated"], True, "C9 要求 isolated 为 true")
        self.assertEqual(Path(cfg["dataDir"]).resolve(), DEFAULT_PREVIEW_DATA_DIR.resolve())
        self.assertEqual(cfg["port"], DEFAULT_PREVIEW_PORT)
        self.assertNotEqual(Path(cfg["dataDir"]).resolve(), ACCEPTANCE_DATA_DIR.resolve())
        self.assertNotEqual(cfg["port"], ACCEPTANCE_PORT)


# --------------------------------------------------------------------------
# 2. 预览写入不影响验收数据
# --------------------------------------------------------------------------
class PreviewWriteDoesNotTouchAcceptanceTest(PreviewTestBase):
    def test_preview_writes_leave_acceptance_data_untouched(self) -> None:
        acceptance_before = self.seed_acceptance()
        preview = self.start_preview()

        self.assertEqual(preview.health()["status"], "ok")

        created = preview.create("预览专属记录")
        self.assertEqual(created["title"], "预览专属记录")

        # 预览数据落在预览目录
        self.assertEqual(titles_of(self.preview_dir), ["预览专属记录"])
        # 验收数据文件逐字节未变
        self.assertEqual(
            read_data_file(self.acceptance_dir),
            acceptance_before,
            "预览写入不得修改验收数据文件",
        )
        # 预览看不到验收记录
        self.assertEqual(
            [t["title"] for t in preview.get_todos()], ["预览专属记录"]
        )

    def test_acceptance_writes_do_not_leak_into_preview(self) -> None:
        preview = self.start_preview()
        acceptance = self.start_acceptance()

        acceptance.create("仅验收可见")
        preview.create("仅预览可见")

        self.assertEqual([t["title"] for t in preview.get_todos()], ["仅预览可见"])
        self.assertEqual([t["title"] for t in acceptance.get_todos()], ["仅验收可见"])
        self.assertEqual(titles_of(self.preview_dir), ["仅预览可见"])
        self.assertEqual(titles_of(self.acceptance_dir), ["仅验收可见"])


# --------------------------------------------------------------------------
# 3. 预览重启后记录保留
# --------------------------------------------------------------------------
class PreviewRestartKeepsRecordsTest(PreviewTestBase):
    def test_preview_records_survive_restart_and_acceptance_untouched(self) -> None:
        acceptance_before = self.seed_acceptance()

        preview = self.start_preview()
        preview.create("预览记录 A")
        preview.create("预览记录 B")
        preview.stop()

        # 停服后预览数据真实落盘在预览目录
        self.assertEqual(sorted(titles_of(self.preview_dir)), ["预览记录 A", "预览记录 B"])

        restarted = self.start_preview()
        self.assertEqual(
            sorted(t["title"] for t in restarted.get_todos()),
            ["预览记录 A", "预览记录 B"],
            "预览重启后应保留预览自己的记录",
        )
        # 重启后验收数据依旧未被改动
        self.assertEqual(read_data_file(self.acceptance_dir), acceptance_before)


# --------------------------------------------------------------------------
# 4. 预览与验收同时运行、数据互不连接
# --------------------------------------------------------------------------
class PreviewAndAcceptanceParallelTest(PreviewTestBase):
    def test_parallel_services_use_separate_data_files(self) -> None:
        self.assertNotEqual(self.preview_port, self.acceptance_port)

        preview = self.start_preview()
        acceptance = self.start_acceptance()

        preview.create("预览并行记录")
        acceptance.create("验收并行记录")

        self.assertEqual([t["title"] for t in preview.get_todos()], ["预览并行记录"])
        self.assertEqual([t["title"] for t in acceptance.get_todos()], ["验收并行记录"])
        self.assertEqual(titles_of(self.preview_dir), ["预览并行记录"])
        self.assertEqual(titles_of(self.acceptance_dir), ["验收并行记录"])


# --------------------------------------------------------------------------
# 5. 隔离约束不可被绕过
# --------------------------------------------------------------------------
class PreviewRejectsAcceptanceTargetsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="todo-preview-bad-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_preview(self, data_dir: Path, port: int) -> subprocess.CompletedProcess:
        env = {
            **dict(os.environ),
            "PREVIEW_DATA_DIR": str(data_dir),
            "PREVIEW_PORT": str(port),
        }
        return subprocess.run(
            ["node", str(PREVIEW_PATH)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_preview_refuses_acceptance_data_dir(self) -> None:
        acceptance_before = read_data_file(ACCEPTANCE_DATA_DIR)
        completed = self._run_preview(ACCEPTANCE_DATA_DIR, free_port())
        self.assertNotEqual(completed.returncode, 0, "预览不得使用验收数据目录")
        self.assertIn("数据目录", completed.stderr)
        self.assertEqual(
            read_data_file(ACCEPTANCE_DATA_DIR),
            acceptance_before,
            "预览启动失败时不得改动验收数据",
        )

    def test_preview_refuses_acceptance_port(self) -> None:
        preview_dir = self.tmp / "data-preview"
        preview_dir.mkdir(parents=True, exist_ok=True)
        completed = self._run_preview(preview_dir, ACCEPTANCE_PORT)
        self.assertNotEqual(completed.returncode, 0, "预览不得使用验收端口")
        self.assertIn("端口", completed.stderr)


if __name__ == "__main__":
    unittest.main()
