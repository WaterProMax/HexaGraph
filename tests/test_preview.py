"""T-07 验收测试：预览实例数据隔离（F7 / C9）。

全部断言都通过真实子进程（`node src/preview.js` / `node server.js`）+ 真实 HTTP
请求 + 真实文件读写完成，不使用模块加载、纯函数返回值或测试自身注入的环境变量
自证隔离。

覆盖：
  1. 默认隔离：不注入任何预览环境变量时，预览真实落盘到 <repo>/data-preview、
     监听 3100，与验收默认目录 <repo>/data、默认端口 3000 不同；C9 的 isolated
     由真实落盘位置与监听端口推导为 true
  2. 预览写入不影响验收数据：验收数据文件在预览写入前后逐字节一致，
     且预览看不到验收记录、验收看不到预览记录
  3. 预览重启后记录保留：停服后用同一预览数据目录重启，记录仍在，
     且验收数据依旧未被改动
  4. 预览与验收服务同时运行、数据互不连接（各自数据文件分别落盘）
  5. 预览拒绝使用验收数据目录 / 验收端口（隔离约束不可被绕过）

环境变量注入约定（避免测试自身掩盖隔离缺陷）：
  - 预览进程只注入 PREVIEW_DATA_DIR / PREVIEW_PORT
  - 验收进程只注入 DATA_DIR / PORT / HOST
  - 默认隔离用例不注入任何预览变量，并显式把 DATA_DIR/PORT 指向验收目标，
    以证明预览不会误读验收变量

所有测试都使用 tempfile 创建的独立临时目录，绝不写入仓库默认 data/ 或 data-preview/。
「真默认路径」用例在无法安全执行时（默认端口被占用 / 仓库默认预览目录已存在）
明确 skip 并说明原因；「显式注入退化路径」由独立用例覆盖，保证默认值解析逻辑
与注入生效逻辑分别被真实执行。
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

# 预览/验收进程各自只应读取的环境变量
PREVIEW_ENV_KEYS = ("PREVIEW_DATA_DIR", "PREVIEW_PORT", "PREVIEW_HOST")
ACCEPTANCE_ENV_KEYS = ("DATA_DIR", "PORT", "HOST")


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def free_port() -> int:
    """获取一个当前空闲的端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def port_is_free(port: int) -> bool:
    """判断端口当前是否可绑定（未被占用）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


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
    """读取数据文件中记录的标题列表（不存在视为空）。

    数据文件格式由 C7 决定：<dataDir>/todos.json 为记录数组。
    """
    raw = read_data_file(data_dir)
    if raw is None or raw.strip() == "":
        return []
    return [item["title"] for item in json.loads(raw)]


def dirs_are_isolated(a: Path, b: Path) -> bool:
    """判断两个目录是否互不相同且互不嵌套（避免共享/包含数据）。

    使用 os.path.commonpath 做稳健的嵌套判断，避免字符串前缀在大小写不敏感
    文件系统或符号链接解析后产生误判。
    """
    left = os.path.realpath(str(a))
    right = os.path.realpath(str(b))
    if os.path.normcase(left) == os.path.normcase(right):
        return False
    common = os.path.commonpath([left, right])
    # 若公共路径等于任一目录，说明存在包含关系（嵌套）
    return os.path.normcase(common) != os.path.normcase(left) and os.path.normcase(
        common
    ) != os.path.normcase(right)


def clean_env() -> dict[str, str]:
    """构造干净的子进程环境：剔除所有预览/验收相关变量，避免宿主环境干扰。"""
    env = dict(os.environ)
    for key in PREVIEW_ENV_KEYS + ACCEPTANCE_ENV_KEYS:
        env.pop(key, None)
    return env


class NodeProcess:
    """真实 node 子进程（预览或验收服务），只注入该角色自己的环境变量。"""

    def __init__(
        self,
        script: Path,
        data_dir: Path | None,
        port: int | None,
        env: dict[str, str],
    ) -> None:
        self.script = script
        self.data_dir = data_dir
        self.port = port
        self.env = env
        self.child: subprocess.Popen | None = None
        self.stdout = ""
        self.stderr = ""

    def start(self) -> NodeProcess:
        self.child = subprocess.Popen(
            ["node", str(self.script)],
            cwd=str(REPO_ROOT),
            env={**clean_env(), **self.env},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if self.port is not None:
            try:
                wait_for_port(self.port)
            except AssertionError:
                self.stop()
                raise AssertionError(
                    f"{self.script.name} 未在端口 {self.port} 就绪；"
                    f"stdout={self.stdout!r} stderr={self.stderr!r}"
                )
        return self

    def stop(self) -> None:
        """优雅停止进程（SIGTERM），超时再强杀，并确认端口已释放。"""
        if self.child is None:
            return
        child = self.child
        if child.poll() is None:
            child.terminate()
            try:
                out, err = child.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                out, err = child.communicate(timeout=10)
        else:
            out, err = child.communicate(timeout=10)
        self.stdout = out or ""
        self.stderr = err or ""
        self.child = None
        if self.port is not None:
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
    """真实预览实例（src/preview.js），只注入 PREVIEW_* 变量。"""

    def __init__(self, data_dir: Path | None, port: int | None) -> None:
        env: dict[str, str] = {}
        if data_dir is not None:
            env["PREVIEW_DATA_DIR"] = str(data_dir)
        if port is not None:
            env["PREVIEW_PORT"] = str(port)
        super().__init__(PREVIEW_PATH, data_dir, port, env)


class AcceptanceProcess(NodeProcess):
    """真实验收/正式服务（server.js），只注入 DATA_DIR/PORT/HOST。"""

    def __init__(self, data_dir: Path, port: int) -> None:
        super().__init__(
            SERVER_PATH,
            data_dir,
            port,
            {"DATA_DIR": str(data_dir), "PORT": str(port), "HOST": "127.0.0.1"},
        )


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
        """写入验收数据并返回其原始内容，用于前后逐字节比对。

        文件格式遵循 C7：<dataDir>/todos.json 为记录数组。
        """
        seed = [{"id": "acceptance-1", "title": "验收记录", "done": False}]
        (self.acceptance_dir / "todos.json").write_text(
            json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        content = read_data_file(self.acceptance_dir)
        assert content is not None
        return content


# --------------------------------------------------------------------------
# 1. 默认隔离（C9：dataDir 独立、isolated 为 true）
# --------------------------------------------------------------------------
class DefaultIsolationTest(unittest.TestCase):
    """不注入任何预览变量时，预览真实落盘/监听位置与验收默认值不同。"""

    def setUp(self) -> None:
        self.processes: list[NodeProcess] = []
        self.created_paths: list[Path] = []
        # 记录测试开始前仓库默认预览目录是否已存在，避免误删真实数据
        self.preview_dir_preexisting = DEFAULT_PREVIEW_DATA_DIR.exists()

    def tearDown(self) -> None:
        for proc in self.processes:
            proc.stop()
        # 只清理本测试自己创建的目录，绝不删除测试前已存在的真实数据
        if not self.preview_dir_preexisting:
            shutil.rmtree(DEFAULT_PREVIEW_DATA_DIR, ignore_errors=True)
        for path in self.created_paths:
            shutil.rmtree(path, ignore_errors=True)

    def test_default_preview_dir_and_port_differ_from_acceptance(self) -> None:
        """静态隔离断言：默认目录/端口与验收默认值不同且互不嵌套。"""
        self.assertTrue(
            dirs_are_isolated(DEFAULT_PREVIEW_DATA_DIR, ACCEPTANCE_DATA_DIR),
            "预览默认数据目录必须与验收默认数据目录不同且互不嵌套",
        )
        self.assertNotEqual(
            DEFAULT_PREVIEW_PORT, ACCEPTANCE_PORT, "预览默认端口必须与验收默认端口不同"
        )

    def test_true_default_path_lands_isolated(self) -> None:
        """真默认路径：完全不注入任何预览变量，预览必须落盘到默认预览目录、
        监听默认预览端口，且不误读 DATA_DIR/PORT。

        若默认预览目录已存在或默认端口被占用，无法安全执行真默认路径，
        明确 skip 并说明原因（由 test_explicit_preview_env_overrides_defaults
        覆盖注入生效逻辑）。
        """
        if self.preview_dir_preexisting:
            self.skipTest(
                f"仓库默认预览目录已存在（{DEFAULT_PREVIEW_DATA_DIR}），"
                "为避免污染真实数据，跳过真默认路径用例"
            )
        if not port_is_free(DEFAULT_PREVIEW_PORT):
            self.skipTest(
                f"默认预览端口 {DEFAULT_PREVIEW_PORT} 已被占用，跳过真默认路径用例"
            )

        acceptance_dir = Path(tempfile.mkdtemp(prefix="todo-acceptance-default-"))
        self.created_paths.append(acceptance_dir)
        acceptance_seed = [{"id": "acc-1", "title": "验收默认记录", "done": False}]
        (acceptance_dir / "todos.json").write_text(
            json.dumps(acceptance_seed, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        acceptance_before = read_data_file(acceptance_dir)

        # 预览进程：不注入任何 PREVIEW_*，但宿主环境塞入验收变量，预览不得读取
        proc = NodeProcess(
            PREVIEW_PATH,
            DEFAULT_PREVIEW_DATA_DIR,
            DEFAULT_PREVIEW_PORT,
            {
                "DATA_DIR": str(acceptance_dir),
                "PORT": str(ACCEPTANCE_PORT),
                "HOST": "127.0.0.1",
            },
        )
        self.processes.append(proc)
        proc.start()

        try:
            self.assertEqual(proc.health()["status"], "ok")
            proc.create("默认预览记录")

            # 真实落盘位置：默认预览目录，而不是验收目录
            self.assertEqual(
                titles_of(DEFAULT_PREVIEW_DATA_DIR),
                ["默认预览记录"],
                "未注入预览变量时，预览应写入默认预览目录 data-preview",
            )
            self.assertEqual(
                read_data_file(acceptance_dir),
                acceptance_before,
                "预览不得写入验收数据目录（DATA_DIR 指向的目录）",
            )

            # 真实监听端口：默认预览端口，而不是验收端口
            self.assertEqual(proc.port, DEFAULT_PREVIEW_PORT)
            self.assertNotEqual(proc.port, ACCEPTANCE_PORT)

            # C9 isolated 由真实落盘位置与监听端口推导
            data_isolated = dirs_are_isolated(
                DEFAULT_PREVIEW_DATA_DIR, acceptance_dir
            )
            port_isolated = proc.port != ACCEPTANCE_PORT
            self.assertTrue(
                data_isolated and port_isolated,
                "预览真实数据目录与端口必须与验收隔离（C9 isolated 应为 true）",
            )
        finally:
            proc.stop()

    def test_explicit_preview_env_overrides_defaults(self) -> None:
        """显式注入 PREVIEW_DATA_DIR/PREVIEW_PORT 时，预览必须使用注入值，
        且仍不误读 DATA_DIR/PORT、不写入验收目录。"""
        acceptance_dir = Path(tempfile.mkdtemp(prefix="todo-acceptance-env-"))
        self.created_paths.append(acceptance_dir)
        acceptance_seed = [{"id": "acc-2", "title": "验收注入记录", "done": False}]
        (acceptance_dir / "todos.json").write_text(
            json.dumps(acceptance_seed, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        acceptance_before = read_data_file(acceptance_dir)

        preview_dir = Path(tempfile.mkdtemp(prefix="todo-preview-env-"))
        self.created_paths.append(preview_dir)
        preview_port = free_port()

        proc = NodeProcess(
            PREVIEW_PATH,
            preview_dir,
            preview_port,
            {
                "PREVIEW_DATA_DIR": str(preview_dir),
                "PREVIEW_PORT": str(preview_port),
                "DATA_DIR": str(acceptance_dir),
                "PORT": str(ACCEPTANCE_PORT),
                "HOST": "127.0.0.1",
            },
        )
        self.processes.append(proc)
        proc.start()

        try:
            self.assertEqual(proc.health()["status"], "ok")
            proc.create("注入预览记录")

            # 注入值生效：落盘到注入的预览目录
            self.assertEqual(
                titles_of(preview_dir),
                ["注入预览记录"],
                "预览应使用 PREVIEW_DATA_DIR 注入的目录",
            )
            # 监听注入的预览端口
            self.assertEqual(proc.port, preview_port)
            self.assertNotEqual(proc.port, ACCEPTANCE_PORT)
            # 验收数据未被改动
            self.assertEqual(
                read_data_file(acceptance_dir),
                acceptance_before,
                "预览不得写入验收数据目录（DATA_DIR 指向的目录）",
            )
        finally:
            proc.stop()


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
    """预览拒绝验收目标：断言行为（非零退出 + 拒绝原因关键字 + 验收数据未被改动），
    不耦合实现的完整错误文案措辞。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="todo-preview-bad-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_preview(self, data_dir: Path, port: int) -> subprocess.CompletedProcess:
        env = {
            **clean_env(),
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
        port = free_port()
        completed = self._run_preview(ACCEPTANCE_DATA_DIR, port)
        self.assertNotEqual(completed.returncode, 0, "预览不得使用验收数据目录")
        # 拒绝原因：错误信息应指向数据目录冲突（宽松关键字断言）
        self.assertIn(
            "数据目录",
            completed.stderr,
            f"拒绝原因应指向数据目录冲突，实际 stderr={completed.stderr!r}",
        )
        # 行为断言：验收数据未被改动
        self.assertEqual(
            read_data_file(ACCEPTANCE_DATA_DIR),
            acceptance_before,
            "预览启动失败时不得改动验收数据",
        )
        # 行为断言：没有在预览端口上留下监听服务
        self.assertTrue(port_is_free(port), "预览启动失败后不应残留监听端口")

    def test_preview_refuses_acceptance_port(self) -> None:
        preview_dir = self.tmp / "data-preview"
        preview_dir.mkdir(parents=True, exist_ok=True)
        completed = self._run_preview(preview_dir, ACCEPTANCE_PORT)
        self.assertNotEqual(completed.returncode, 0, "预览不得使用验收端口")
        # 拒绝原因：错误信息应指向端口冲突（宽松关键字断言）
        self.assertIn(
            "端口",
            completed.stderr,
            f"拒绝原因应指向端口冲突，实际 stderr={completed.stderr!r}",
        )
        # 行为断言：拒绝启动后没有写入任何预览数据
        self.assertIsNone(
            read_data_file(preview_dir),
            "预览因端口冲突拒绝启动时不应写入数据文件",
        )
        # 行为断言：验收端口未被预览占用
        self.assertTrue(port_is_free(ACCEPTANCE_PORT), "预览不得占用验收端口")


if __name__ == "__main__":
    unittest.main()
