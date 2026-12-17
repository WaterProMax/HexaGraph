"""Open only the registered project through the locally installed developer tools."""
import os
import subprocess
from pathlib import Path

from app.workflow.delivery import inspect_delivery
from app.workspace.local_run import LocalRunError


def devtools_cli():
    configured = os.environ.get("TEST3_WECHAT_CLI")
    if configured:
        path = Path(configured)
        if path.is_absolute() and path.name.lower() in {"cli.bat", "cli"} and path.is_file():
            return path.resolve()
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if parent := os.environ.get(key):
            for name in ("微信web开发者工具", "微信开发者工具", "Tencent/微信web开发者工具"):
                cli = Path(parent) / name / "cli.bat"
                if cli.is_file():
                    return cli.resolve()
    mac = Path("/Applications/wechatwebdevtools.app/Contents/MacOS/cli")
    return mac if mac.is_file() else None


def open_wechat(root: Path):
    root = root.resolve()
    cli = devtools_cli()
    if cli is None:
        raise LocalRunError("未找到微信开发者工具。请先安装，或将 TEST3_WECHAT_CLI 指向安装目录的 cli.bat 后重启工作台后端。")
    if (cli.is_relative_to(root) or any(ch in str(root) + str(cli) for ch in '"&|<>^%!\r\n')
            or any(ch in str(root) for ch in "()")):
        raise LocalRunError("项目或工具路径包含不支持的字符，或工具位于项目内，请检查安装路径。")
    delivery = inspect_delivery(root, compile_assets=True)
    if delivery["kind"] != "wechat" or not delivery["compiled"]:
        raise LocalRunError("小程序检查未通过：" + "；".join(delivery["issues"][:3]))
    try:
        result = subprocess.run([str(cli), "open", "--project", str(root)], cwd=cli.parent,
                                timeout=45, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise LocalRunError("开发者工具响应超时，请检查是否已打开及登录状态。") from exc
    except OSError as exc:
        raise LocalRunError("无法调用微信开发者工具，请检查本机安装和访问权限。") from exc
    if result.returncode:
        raise LocalRunError("打开失败，请在微信开发者工具登录，并检查「设置 → 安全设置 → 服务端口」及项目 AppID。")
    return {"message": "已请求打开项目，请在微信开发者工具中查看编译结果。"}
