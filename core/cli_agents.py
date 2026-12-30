# -*- coding: utf-8 -*-
"""主流大厂 CLI Agent 统一接入层：检测安装与登录状态、一键自动安装、唤起登录、无黑框非交互调用。

支持无需 API Key 直接复用本机已登录的大厂 Agent CLI（Claude Code / Codex / Gemini CLI / Qwen Code / OpenCode / Kimi CLI）。
硬约束：绝不读取或复制任何凭据内容到本程序文件或日志，仅探测凭据文件是否存在以提示登录态。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core.jev_client import JevError

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# 当前已核实的 npm codex.cmd 和 Codex 0.180.0 的 bin/codex.js 启动器。
_CODEX_NPM_SHIM_SHA256 = "c54db6755e710c39703f7c37512f9e35ed41042d8080558d2b84b8d2694323c3"
_CODEX_NPM_LAUNCHER_SHA256 = "f9b71b1aa583ce0044f5b064997068db96696706e1922eff0dd071e25d9e6004"


def _parse_proxy_server(raw: str) -> tuple[str | None, str | None]:
    """解析 Windows Internet Settings 中的 ProxyServer 字段，返回 (http_proxy, https_proxy)。"""
    s = str(raw or "").strip()
    if not s:
        return None, None

    def _fmt(val: str, default_scheme: str = "http") -> str:
        v = val.strip()
        if not v:
            return ""
        if "://" in v:
            return v
        return f"{default_scheme}://{v}"

    if "=" in s:
        mapping: dict[str, str] = {}
        for part in s.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            mapping[k.strip().lower()] = v.strip()
        http_v = _fmt(mapping.get("http", "")) or _fmt(mapping.get("socks", ""), "socks5")
        https_v = _fmt(mapping.get("https", "")) or http_v
        return (http_v or None), (https_v or None)

    url = _fmt(s)
    return (url or None), (url or None)


def _get_windows_system_proxy() -> tuple[str | None, str | None]:
    """读取 Windows 当前用户开启的系统代理（仅在 ProxyEnable=1 时返回）。"""
    if sys.platform != "win32":
        return None, None
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return None, None
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            return _parse_proxy_server(str(server or ""))
    except Exception:
        return None, None


def _env_with_system_proxy(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """为 Node.js 等不自动读取 Windows 注册表代理的 CLI 子进程补齐代理环境变量（不覆盖已有值）。"""
    env = dict(os.environ if base_env is None else base_env)
    has_http = any(env.get(k, "").strip() for k in ("HTTP_PROXY", "http_proxy"))
    has_https = any(env.get(k, "").strip() for k in ("HTTPS_PROXY", "https_proxy"))
    if has_http and has_https:
        return env
    http_p, https_p = _get_windows_system_proxy()
    if http_p and not has_http:
        env["HTTP_PROXY"] = http_p
        env["http_proxy"] = http_p
    if https_p and not has_https:
        env["HTTPS_PROXY"] = https_p
        env["https_proxy"] = https_p
    return env


@dataclass(frozen=True)
class CliAgentSpec:
    id: str
    name: str
    vendor: str
    cmd: str
    install_kind: str        # "npm" | "pip"
    install_pkg: str
    login_cmd: tuple[str, ...]
    auth_files: tuple[str, ...]   # 相对于 HOME 或 APPDATA 的常见登录态文件路径（只做存在性判断）
    auth_envs: tuple[str, ...]    # 可选环境变量凭据名
    default_hint: str


CLI_AGENTS: dict[str, CliAgentSpec] = {
    "claude": CliAgentSpec(
        id="claude",
        name="Claude Code",
        vendor="Anthropic",
        cmd="claude",
        install_kind="npm",
        install_pkg="@anthropic-ai/claude-code",
        login_cmd=("claude",),
        auth_files=(".claude/.credentials.json", ".claude.json", ".claude/settings.json"),
        auth_envs=("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"),
        default_hint="默认 Claude",
    ),
    "codex": CliAgentSpec(
        id="codex",
        name="Codex CLI",
        vendor="OpenAI",
        cmd="codex",
        install_kind="npm",
        install_pkg="@openai/codex",
        login_cmd=("codex", "login"),
        auth_files=(".codex/auth.json",),
        auth_envs=("OPENAI_API_KEY",),
        default_hint="默认 Codex",
    ),
    "gemini": CliAgentSpec(
        id="gemini",
        name="Gemini CLI",
        vendor="Google",
        cmd="gemini",
        install_kind="npm",
        install_pkg="@google/gemini-cli",
        login_cmd=("gemini",),
        auth_files=(".gemini/oauth_creds.json", ".gemini/google_accounts.json"),
        auth_envs=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        default_hint="默认 Gemini",
    ),
    "qwen": CliAgentSpec(
        id="qwen",
        name="Qwen Code",
        vendor="阿里通义",
        cmd="qwen",
        install_kind="npm",
        install_pkg="@qwen-code/qwen-code",
        login_cmd=("qwen",),
        auth_files=(".qwen/oauth_creds.json", ".qwen/settings.json"),
        auth_envs=("DASHSCOPE_API_KEY", "OPENAI_API_KEY"),
        default_hint="默认 Qwen",
    ),
    "opencode": CliAgentSpec(
        id="opencode",
        name="OpenCode",
        vendor="OpenCode",
        cmd="opencode",
        install_kind="npm",
        install_pkg="opencode-ai",
        login_cmd=("opencode", "auth", "login"),
        auth_files=(".local/share/opencode/auth.json", ".config/opencode/opencode.json"),
        auth_envs=("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"),
        default_hint="默认模型",
    ),
    "kimi": CliAgentSpec(
        id="kimi",
        name="Kimi CLI",
        vendor="月之暗面",
        cmd="kimi",
        install_kind="pip",
        install_pkg="kimi-cli",
        login_cmd=("kimi",),
        auth_files=(".kimi/credentials.json", ".kimi/config.toml"),
        auth_envs=("MOONSHOT_API_KEY", "KIMI_API_KEY"),
        default_hint="默认 Kimi",
    ),
}


def resolve_executable(cmd: str) -> str | None:
    """在 PATH 与常见 Windows npm/pnpm/bun/volta/Python 全局目录中解析可执行文件路径。"""
    candidates = [f"{cmd}.cmd", f"{cmd}.exe", f"{cmd}.bat", cmd] if sys.platform == "win32" else [cmd]
    for name in candidates:
        hit = shutil.which(name)
        if hit:
            return hit
    if sys.platform == "win32":
        home = os.path.expanduser("~")
        extra_dirs = [
            os.path.join(os.environ.get("APPDATA", ""), "npm"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "pnpm"),
            os.path.join(home, ".bun", "bin"),
            os.path.join(home, ".volta", "bin"),
            os.path.join(home, ".local", "bin"),
            os.path.join(os.environ.get("NVM_SYMLINK", "")),
            os.path.dirname(sys.executable),
        ]
        for d in extra_dirs:
            if not d or not os.path.isdir(d):
                continue
            for name in candidates:
                p = os.path.join(d, name)
                if os.path.isfile(p):
                    return p
    return None


def _is_windows_x64_executable(path: Path) -> bool:
    with path.open("rb") as binary:
        header = binary.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            return False
        binary.seek(int.from_bytes(header[60:], "little"))
        return binary.read(6) == b"PE\0\0\x64\x86"


def _codex_npm_launch(exe: str, env: dict[str, str], cwd: str) -> tuple[str, dict[str, str]]:
    """仅在默认的 Windows 用户 npm 安装中直启其已核实的 x64 Codex。"""
    fallback = (exe, env)
    if sys.platform != "win32" or any(env.get(key) for key in (
        "NODE_OPTIONS", "NODE_PATH", "NPM_CONFIG_USER_AGENT", "NPM_EXECPATH",
    )):
        return fallback

    try:
        npm_dir = Path.home() / "AppData" / "Roaming" / "npm"
        if Path(exe) != npm_dir / "codex.cmd":
            return fallback

        # npm 的 cmd 包装器在没有同目录的 node.exe 时会在 cwd 和 PATH 找 Node。
        path_env = env.get("PATH", "")
        if any(not Path(folder).is_absolute() for folder in path_env.split(os.pathsep)):
            return fallback
        shims = env.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
        if (npm_dir / "node.exe").exists() or any(
            (Path(cwd) / f"node{suffix}").is_file() for suffix in {"", ".EXE", *shims}
        ):
            return fallback
        node = Path(shutil.which("node", path=path_env) or "")
        program_files = env.get("PROGRAMFILES")
        if not program_files or node != Path(program_files) / "nodejs" / "node.exe":
            return fallback
        if node.resolve(strict=True) != node or not _is_windows_x64_executable(node):
            return fallback

        package = npm_dir / "node_modules" / "@openai" / "codex"
        if any(
            parent.name == "packages" or (parent / "node_modules" / ".modules.yaml").exists()
            for parent in (package, *package.parents)
        ):
            return fallback

        entrypoint = package / "bin" / "codex.js"
        manifest = package / "package.json"
        platform_name = "@openai/codex-win32-x64"
        platform_pkg = package / "node_modules" / "@openai" / "codex-win32-x64"
        platform_manifest = platform_pkg / "package.json"
        native = platform_pkg / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
        for path in (Path(exe), entrypoint, manifest, platform_manifest, native):
            if path.resolve(strict=True) != path:
                return fallback

        if hashlib.sha256(Path(exe).read_bytes()).hexdigest() != _CODEX_NPM_SHIM_SHA256:
            return fallback
        if hashlib.sha256(entrypoint.read_bytes()).hexdigest() != _CODEX_NPM_LAUNCHER_SHA256:
            return fallback
        main = json.loads(manifest.read_text(encoding="utf-8"))
        installed = json.loads(platform_manifest.read_text(encoding="utf-8"))
        native_version = f"{main['version']}-win32-x64"
        if (
            main["name"] != "@openai/codex"
            or main["bin"]["codex"] != "bin/codex.js"
            or main["optionalDependencies"][platform_name] != f"npm:@openai/codex@{native_version}"
            or installed["name"] != main["name"]
            or installed["version"] != native_version
            or installed["os"] != ["win32"]
            or installed["cpu"] != ["x64"]
            or not _is_windows_x64_executable(native)
        ):
            return fallback
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return fallback

    # 与已核实的 Windows Codex npm 启动器使用相同的进程环境。
    native_env = dict(env)
    for key in ("CODEX_MANAGED_BY_BUN", "CODEX_MANAGED_BY_PNPM", "CODEX_MANAGED_BY_VITE_PLUS",
                "OSC7577_TOKEN", "PROGRAM_RESUME_TOKEN"):
        native_env.pop(key, None)
    native_env.update(CODEX_MANAGED_BY_NPM="1", CODEX_MANAGED_PACKAGE_ROOT=str(package))
    return str(native), native_env


def _has_auth(spec: CliAgentSpec) -> bool:
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA", "")
    localapp = os.environ.get("LOCALAPPDATA", "")
    for rel in spec.auth_files:
        for base in (home, appdata, localapp):
            if not base:
                continue
            p = os.path.join(base, *rel.split("/"))
            try:
                if os.path.isfile(p) and os.path.getsize(p) > 2:
                    return True
            except OSError:
                pass
    for env_name in spec.auth_envs:
        if os.environ.get(env_name, "").strip():
            return True
    return False


def detect_agent(agent_id: str) -> dict:
    """探测单个 CLI Agent 状态：installed / logged_in / executable / status_text。"""
    spec = CLI_AGENTS[agent_id]
    exe = resolve_executable(spec.cmd)
    installed = bool(exe)
    logged_in = installed and _has_auth(spec)
    if logged_in:
        status_text = "已登录可用"
    elif installed:
        status_text = "已安装 · 待登录"
    else:
        status_text = "未安装"
    return {
        "id": spec.id,
        "name": spec.name,
        "vendor": spec.vendor,
        "installed": installed,
        "logged_in": logged_in,
        "executable": exe or "",
        "status_text": status_text,
    }


def detect_all() -> list[dict]:
    return [detect_agent(aid) for aid in CLI_AGENTS]


def find_best_ready_agent() -> str | None:
    """自动挑选最优可用 Agent：优先已安装且已登录，其次已安装。"""
    statuses = detect_all()
    for st in statuses:
        if st["logged_in"]:
            return st["id"]
    for st in statuses:
        if st["installed"]:
            return st["id"]
    return None


def install_agent(agent_id: str, on_progress: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """一键安装指定 CLI Agent（npm install -g 或 pip install），返回 (成功与否, 结果说明)。"""
    spec = CLI_AGENTS[agent_id]
    if spec.install_kind == "npm":
        npm = resolve_executable("npm")
        if not npm:
            return False, "未检测到 Node.js / npm，请先安装 Node.js（nodejs.org）后再点自动安装。"
        cmd = [npm, "install", "-g", spec.install_pkg]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade", spec.install_pkg]

    if on_progress:
        on_progress(f"正在安装 {spec.name}（{spec.install_pkg}）…")
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            env=_env_with_system_proxy(),
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0:
            st = detect_agent(agent_id)
            if st["logged_in"]:
                return True, f"{spec.name} 安装成功并已检测到登录态，可直接连接！"
            if st["installed"]:
                return True, f"{spec.name} 安装成功！如尚未登录，点击「打开登录」完成授权即可使用。"
            return True, f"{spec.name} 安装完成，请点击刷新检测。"
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = err[-1][:140] if err else f"退出码 {proc.returncode}"
        return False, f"安装失败：{tail}"
    except subprocess.TimeoutExpired:
        return False, "安装超时（网络较慢），请检查网络或手动在终端运行安装命令。"
    except Exception as exc:
        return False, f"安装出错：{str(exc)[:120]}"


def launch_login_terminal(agent_id: str) -> tuple[bool, str]:
    """在新的 Windows 终端中打开该 CLI Agent 的官方登录流程（绝不替用户绕过或代填凭据）。"""
    spec = CLI_AGENTS[agent_id]
    exe = resolve_executable(spec.cmd)
    if not exe:
        return False, f"{spec.name} 尚未安装，请先点击「一键安装」。"
    try:
        if sys.platform == "win32":
            notice = f"正在启动 {spec.name}，首次加载可能需要几秒，请稍候..."
            subprocess.Popen(
                ["cmd.exe", "/k", "echo", notice, "&", "call", exe, *spec.login_cmd[1:]],
                cwd=tempfile.gettempdir(),
                env=_env_with_system_proxy(),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
            return True, f"已打开终端启动 {spec.name} 登录，完成授权后点「自动检测并连接」即可。"
        return False, f"请在终端运行：{' '.join(spec.login_cmd)}"
    except Exception as exc:
        return False, f"无法打开登录终端：{exc}"


def _build_full_prompt(system: str, turns: list[str]) -> str:
    parts = [f"【系统指令】\n{system.strip()}"]
    for i, t in enumerate(turns):
        role = "用户" if i % 2 == 0 else "助手上次输出"
        parts.append(f"【{role}】\n{t.strip()}")
    parts.append("【重要】直接输出最终 JSON 数组，不要调用任何工具，不要输出解释或前后缀。")
    return "\n\n".join(parts)


def _kill_proc_tree(proc: subprocess.Popen, *, force: bool = False) -> None:
    """干净回收子进程树（防止 npm .cmd / MCP / notify 子进程占着管道不退出）。"""
    try:
        if not force and proc.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
            proc.wait(timeout=2)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _finish_codex(proc: subprocess.Popen) -> None:
    """纯文本结果交给界面后回收进程。输出管道由各自的读取线程在 EOF 关闭。"""
    try:
        proc.wait(timeout=0.05)
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc)
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()


def _run_cli_process(
    cmd: list[str],
    *,
    stdin_text: str | None = None,
    timeout: float = 25.0,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
) -> tuple[int, str, str]:
    """安全运行 CLI 子进程：彻底解决 Windows 下 subprocess.run 超时杀不死 .cmd 孙进程导致管道死锁的 bug。"""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd or tempfile.gettempdir(),
        env=env,
        creationflags=_CREATE_NO_WINDOW,
    )
    out_chunks: list[str] = []
    err_chunks: list[str] = []

    def _drain(pipe, sink: list[str]) -> None:
        try:
            if pipe is None:
                return
            for raw in pipe:
                sink.append(raw.decode("utf-8", errors="replace"))
        except Exception:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    try:
        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
                proc.stdin.close()
            except Exception:
                pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_proc_tree(proc, force=True)
            raise
        # 主进程正常退出后，等待管道读线程短暂收尾（防残留孙进程占着管道不关）
        t_out.join(timeout=1.5)
        t_err.join(timeout=1.5)
        if t_out.is_alive() or t_err.is_alive():
            _kill_proc_tree(proc, force=True)
        return int(proc.returncode or 0), "".join(out_chunks), "".join(err_chunks)
    finally:
        if timed_out or proc.poll() is None:
            _kill_proc_tree(proc, force=True)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass
        t_out.join(timeout=0.5)
        t_err.join(timeout=0.5)


def _read_text_quiet(path: str) -> str:
    try:
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read().strip()
    except OSError:
        pass
    return ""


def _looks_like_complete_output(text: str) -> bool:
    """判断 Codex -o 输出文件是否已完整写入（避免读到半截内容）。"""
    s = (text or "").strip()
    if not s:
        return False
    # 去掉 markdown 代码块外皮
    if s.startswith("```"):
        lines = [ln for ln in s.splitlines() if not ln.strip().startswith("```")]
        s = "\n".join(lines).strip()
    if s.startswith("[") and s.endswith("]"):
        try:
            val = json.loads(s)
            return isinstance(val, list) and len(val) > 0
        except Exception:
            return False
    return False


def chat(agent_id: str, system: str, turns: list[str], model: str | None = None,
         timeout: float = 25, thinking: bool = False,
         image_bytes: bytes | None = None, cancelled: Callable[[], bool] | None = None) -> str:
    """通过本地已登录的 CLI Agent 执行一次无黑框纯文本/多模态生成。

    - thinking=False 时对支持推理深度的 CLI（如 Codex / Claude）传低推理档位；
    - thinking=True 时传高推理档位深度推敲；
    - Codex 支持通过 -i 附带单条朋友圈临时图看图，并在 finally 中立即销毁临时文件绝不留存。
    """
    if agent_id not in CLI_AGENTS:
        raise JevError(f"未知的 CLI Agent：{agent_id}")
    if cancelled and cancelled():
        raise JevError("本次起草已取消")
    spec = CLI_AGENTS[agent_id]
    exe = resolve_executable(spec.cmd)
    if not exe:
        raise JevError(f"未检测到 {spec.name}（{spec.cmd}），请先在设置页安装")

    prompt = _build_full_prompt(system, turns)
    model_str = (model or "").strip()

    try:
        if agent_id == "codex":
            import queue as _queue
            import threading as _threading
            import time as _time

            proc: subprocess.Popen | None = None
            tmp_img_path: str | None = None
            cleanup_started = False
            try:
                cwd = tempfile.gettempdir()
                cli_env = _env_with_system_proxy()
                launch_exe, launch_env = _codex_npm_launch(exe, cli_env, cwd)
                cmd = [
                    launch_exe, "exec",
                    "--ignore-user-config",
                    "-c", "features.respect_system_proxy=true",
                    "-c", 'approval_policy="never"',
                    "--skip-git-repo-check",
                    "--ephemeral",
                    "--sandbox", "read-only",
                    "--color", "never",
                    "--effort", "high" if thinking else "low",
                    "--json",
                ]
                if image_bytes:
                    fd, tmp_img_path = tempfile.mkstemp(prefix="jev_moment_", suffix=".jpg")
                    try:
                        with os.fdopen(fd, "wb") as img_f:
                            img_f.write(image_bytes)
                    except Exception:
                        try:
                            os.close(fd)
                        except Exception:
                            pass
                        tmp_img_path = None
                    if tmp_img_path:
                        cmd += ["-i", tmp_img_path]
                if model_str:
                    cmd += ["-m", model_str]
                cmd.append("-")
                pipes = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             cwd=cwd, creationflags=_CREATE_NO_WINDOW)
                try:
                    proc = subprocess.Popen(cmd, env=launch_env, **pipes)
                except OSError:
                    if launch_exe == exe:
                        raise
                    # 只在进程尚未启动时回退，避免重复提交同一请求。
                    proc = subprocess.Popen([exe, *cmd[1:]], env=cli_env, **pipes)
                if cancelled and cancelled():
                    raise JevError("本次起草已取消")
                try:
                    if proc.stdin is not None:
                        proc.stdin.write(prompt.encode("utf-8"))
                        proc.stdin.close()
                except Exception:
                    pass

                out_q: _queue.Queue[str | None] = _queue.Queue()
                err_tail: list[str] = []

                def _pump_out():
                    try:
                        assert proc is not None and proc.stdout is not None
                        with proc.stdout as stream:
                            for raw in stream:
                                out_q.put(raw.decode("utf-8", errors="replace").strip())
                    except Exception:
                        pass
                    finally:
                        out_q.put(None)

                def _pump_err():
                    try:
                        assert proc is not None and proc.stderr is not None
                        with proc.stderr as stream:
                            for raw in stream:
                                ln = raw.decode("utf-8", errors="replace").strip()
                                if ln:
                                    err_tail.append(ln)
                                    if len(err_tail) > 12:
                                        err_tail.pop(0)
                    except Exception:
                        pass

                _threading.Thread(target=_pump_out, daemon=True).start()
                _threading.Thread(target=_pump_err, daemon=True).start()

                # 实时解析 --json 事件流：收到 agent_message 的 final_answer 立即返回，不被后台收尾拖超时！
                effective_timeout = max(timeout, 45.0 if thinking else 28.0)
                deadline = _time.monotonic() + effective_timeout
                last_agent_text = ""
                raw_fallback: list[str] = []
                while True:
                    if cancelled and cancelled():
                        raise JevError("本次起草已取消")
                    rem = deadline - _time.monotonic()
                    if rem <= 0:
                        break
                    try:
                        line = out_q.get(timeout=min(0.1 if cancelled else 0.25, rem))
                    except _queue.Empty:
                        continue
                    if line is None:
                        break
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        raw_fallback.append(line)
                        continue
                    ev_type = ev.get("type")
                    if ev_type == "item.completed":
                        item = ev.get("item") or {}
                        if item.get("type") == "agent_message":
                            msg_txt = str(item.get("text") or "").strip()
                            if msg_txt:
                                last_agent_text = msg_txt
                                if item.get("phase") == "final_answer" or _looks_like_complete_output(msg_txt):
                                    break
                    elif ev_type == "turn.completed":
                        if last_agent_text:
                            break
                    elif ev_type in ("error", "turn.failed"):
                        err_msg = str(ev.get("message") or (ev.get("error") or {}).get("message") or "")[:160]
                        if err_msg and not last_agent_text:
                            raise JevError(f"Codex CLI 调用失败：{err_msg}")

                text = last_agent_text or "\n".join(raw_fallback).strip()
                if not text:
                    if proc.poll() is not None and proc.returncode != 0:
                        tail = err_tail[-1][:160] if err_tail else str(proc.returncode)
                        raise JevError(f"Codex CLI 调用失败：{tail}")
                    raise JevError(f"Codex CLI 响应超时（>{int(effective_timeout)}s）")
                if not tmp_img_path and proc.poll() is None:
                    # 非守护线程保证正常退出时完成回收。传图仍同步清理，避免留下临时图片。
                    try:
                        threading.Thread(target=_finish_codex, args=(proc,), daemon=False).start()
                        cleanup_started = True
                    except RuntimeError:
                        pass  # 解释器正在退出，走原来的同步清理
                return text
            finally:
                if proc is not None and not cleanup_started:
                    _kill_proc_tree(proc)
                    for pipe in (proc.stdin, proc.stdout, proc.stderr):
                        try:
                            if pipe and not pipe.closed:
                                pipe.close()
                        except Exception:
                            pass
                if tmp_img_path:
                    try:
                        os.remove(tmp_img_path)
                    except OSError:
                        pass

        cli_env = _env_with_system_proxy()
        if agent_id == "claude":
            cmd = [
                exe, "-p", "--output-format", "text",
                "--no-session-persistence",
                "--effort", "high" if thinking else "low",
            ]
            if model_str:
                cmd += ["--model", model_str]
            rc, stdout, stderr = _run_cli_process(
                cmd, stdin_text=prompt, timeout=max(timeout, 40.0 if thinking else 25.0),
                env=cli_env, cwd=tempfile.gettempdir(),
            )
        elif agent_id == "gemini":
            # Windows 下 gemini.cmd 批处理参数遇换行会截断，改为 stdin 喂完整上下文 + 单行短 -p + --skip-trust
            cmd = [
                exe, "--skip-trust", "--approval-mode", "plan",
                "-o", "text", "-p", "请严格遵守上述规则，只输出最终 JSON 数组。",
            ]
            if model_str:
                cmd += ["-m", model_str]
            rc, stdout, stderr = _run_cli_process(
                cmd, stdin_text=prompt, timeout=max(timeout, 30.0), env=cli_env, cwd=tempfile.gettempdir(),
            )
        elif agent_id == "qwen":
            cmd = [exe, "-p", "请严格遵守上述规则，只输出最终 JSON 数组。"]
            if model_str:
                cmd += ["-m", model_str]
            rc, stdout, stderr = _run_cli_process(
                cmd, stdin_text=prompt, timeout=timeout, env=cli_env, cwd=tempfile.gettempdir(),
            )
        elif agent_id == "opencode":
            cmd = [exe, "run"]
            if model_str:
                cmd += ["-m", model_str]
            # 规避 Windows .cmd 批处理换行截断，单行化传入
            cmd.append(prompt.replace("\r\n", "\n").replace("\n", " "))
            rc, stdout, stderr = _run_cli_process(
                cmd, timeout=timeout, env=cli_env, cwd=tempfile.gettempdir(),
            )
        else:  # kimi
            cmd = [exe, "--print", "-p", prompt.replace("\r\n", "\n").replace("\n", " ")]
            if model_str:
                cmd += ["-m", model_str]
            rc, stdout, stderr = _run_cli_process(
                cmd, timeout=timeout, env=cli_env, cwd=tempfile.gettempdir(),
            )

        out = (stdout or "").strip()
        err_full = (stderr or "").strip()
        if agent_id == "gemini" and "no longer supported for Gemini Code Assist for individuals" in err_full:
            raise JevError(
                "Gemini CLI 已停止普通个人账号 OAuth 调用，建议切用 Codex CLI，或配置 GEMINI_API_KEY / GOOGLE_CLOUD_PROJECT"
            )
        if rc != 0 and not out:
            err_lines = [ln.strip() for ln in err_full.splitlines() if ln.strip() and not ln.strip().startswith("Warning:")]
            err = (err_lines[-1] if err_lines else err_full)[:160]
            raise JevError(f"{spec.name} 调用失败：{err or rc}")
        if not out:
            raise JevError(f"{spec.name} 未返回内容，请确认已完成登录")
        return out
    except subprocess.TimeoutExpired:
        raise JevError(f"{spec.name} 响应超时（>{int(timeout)}s）")
    except JevError:
        raise
    except Exception as exc:
        raise JevError(f"{spec.name} 启动失败：{str(exc)[:120]}")


if __name__ == "__main__":
    all_st = detect_all()
    assert len(all_st) == 6
    best = find_best_ready_agent()
    print("检测到 CLI Agents:", [(s["id"], s["status_text"]) for s in all_st], "推荐自动连接:", best)
