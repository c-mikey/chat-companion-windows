import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import cli_agents as cli


def _result(status="SUCCESS", response='["可以"]', **details):
    return json.dumps({
        "event": "result",
        "result": {"status": status, "response": response, **details},
    }, ensure_ascii=False).encode("utf-8")


def _check_native_exe(case, tmp_path):
    default_install = tmp_path / "agy" / "bin" / "agy.exe"
    default_install.parent.mkdir(parents=True)
    default_install.touch()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "agy.cmd").touch()
    (workspace / "agy.exe").touch()
    original_cwd = Path.cwd()
    try:
        os.chdir(workspace)
        with patch.dict(os.environ, {"LOCALAPPDATA": str(tmp_path), "PATH": "."}):
            case.assertEqual(cli.resolve_executable("agy"), str(default_install))
            default_install.unlink()
            case.assertIsNone(cli.resolve_executable("agy"))
    finally:
        os.chdir(original_cwd)


def _check_login_status(rc, diagnostic, expected):
    def status(cmd, **kwargs):
        assert cmd == ["agy.exe", "--no-server", "login", "--status"]
        assert kwargs["timeout"] == 4
        assert kwargs["cwd"] == Path(kwargs["env"]["USERPROFILE"])
        assert not kwargs.get("stdin")
        assert kwargs["env"]["AGY_CLI_NONINTERACTIVE_HEADLESS"] == "true"
        assert kwargs["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
        return rc, b"", diagnostic

    with patch.object(cli, "resolve_executable", return_value="agy.exe"), \
         patch.object(cli, "_run_antigravity_process", side_effect=status):
        info = cli.detect_agent("antigravity")
    assert info["installed"]
    assert info["auth_state"] == expected
    assert info["logged_in"] == (expected == "signed_in")


def _check_install_only_and_unsuccessful_probe():
    with patch.object(cli, "resolve_executable", return_value="agy.exe"), \
         patch.object(cli, "_run_antigravity_process", side_effect=subprocess.TimeoutExpired("agy", 4)) as probe:
        assert cli.detect_agent("antigravity", check_login=False)["auth_state"] == "unverified"
        probe.assert_not_called()
        assert not cli.detect_agent("antigravity")["logged_in"]
        probe.assert_called_once()
    with patch.object(cli.subprocess, "run") as run:
        ok, guide = cli.install_agent("antigravity")
        assert not ok and "antigravity.google" in guide
        run.assert_not_called()


def _check_auto_selection():
    agy = {"id": "antigravity", "installed": True, "logged_in": False}
    gemini = {"id": "gemini", "installed": True, "logged_in": False}
    with patch.object(cli, "detect_all", return_value=[agy, gemini]):
        assert cli.find_best_ready_agent() == "gemini"
    with patch.object(cli, "detect_all", return_value=[agy]):
        assert cli.find_best_ready_agent() is None
    with patch.object(cli, "detect_all", return_value=[{**agy, "logged_in": True}]):
        assert cli.find_best_ready_agent() == "antigravity"


def _check_login_console():
    fake_exe = r"C:\A Path\agy.exe"
    with patch.object(cli, "resolve_executable", return_value=fake_exe), \
         patch.object(cli.subprocess, "Popen") as popen:
        assert cli.launch_login_terminal("antigravity")[0]
    args, kwargs = popen.call_args
    assert args == ([fake_exe, "login"],)
    assert kwargs["creationflags"] == subprocess.CREATE_NEW_CONSOLE


def _check_isolated_chat():
    root = None

    def run(cmd, *, cwd, env, timeout, stdin=None, cancelled):
        nonlocal root
        root = Path(env["USERPROFILE"])
        assert cwd == root / "workspace"
        assert not list(cwd.iterdir())
        assert root == Path(env["APPDATA"]) == Path(env["HOME"])
        assert Path(env["ANTIGRAVITY_GEMINI_DIR"]).is_relative_to(root)
        assert Path(env["ANTIGRAVITY_APP_DATA_DIR"]).is_relative_to(root)
        assert "GEMINI_API_KEY" not in env
        assert env["AGY_CLI_NONINTERACTIVE_HEADLESS"] == "true"
        assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
        if cmd[-2:] == ["login", "--status"]:
            assert stdin is None
            return 0, b"", b""
        for flag in ("--disable-slash-commands", "--no-server", "--sandbox", "--model=gemini-3.8-flash-high"):
            assert flag in cmd
        assert not {"--continue", "--conversation", "--server", "--dangerously-skip-permissions"} & set(cmd)
        assert cmd[cmd.index("--input-format") + 1] == "stream-json"
        assert cmd[cmd.index("--output-format") + 1] == "stream-json"
        assert cmd[cmd.index("--effort") + 1] == "high"
        assert 0 < timeout <= 25
        assert abs(float(cmd[cmd.index("--print-timeout") + 1][:-1]) - timeout) < 0.001
        config = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text(encoding="utf-8"))
        assert config["toolPermission"] == "strict"
        assert config["allowNonWorkspaceAccess"] is config["useG1Credits"] is False
        assert config["showHeadlessSessions"] is False
        assert set(config["permissions"]["deny"]) == {
            "read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "command(*)", "mcp(*)",
        }
        assert len(stdin.splitlines()) == 1
        event = json.loads(stdin)
        assert event["event"] == "user"
        content = event["message"]["content"]
        assert "合成样例\n下一行" in content
        assert "＠conversation:id" in content
        assert not any("合成样例" in arg for arg in cmd)
        return 0, b'{"event":"init"}\n{"event":"step_update"}\n' + _result(), b""

    with patch.dict(os.environ, {
        "GEMINI_API_KEY": "synthetic-private-key",
        "ANTIGRAVITY_GEMINI_DIR": "synthetic-user-profile",
    }), patch.object(cli, "resolve_executable", return_value="agy.exe"), \
         patch.object(cli, "_run_antigravity_process", side_effect=run) as process:
        assert cli.chat(
            "antigravity", "系统", ["合成样例\n下一行 @conversation:id"],
            model="gemini-3.8-flash-high", thinking=True,
        ) == '["可以"]'
    assert process.call_count == 2
    assert root is not None and not root.exists()


def _check_cli_error(case, rc, stdout, stderr, message):
    with patch.object(cli, "resolve_executable", return_value="agy.exe"), \
         patch.object(cli, "_probe_antigravity_auth", return_value="signed_in"), \
         patch.object(cli, "_run_antigravity_process", return_value=(rc, stdout, stderr)):
        with case.assertRaisesRegex(cli.JevError, message):
            cli.chat("antigravity", "系统", ["合成样例"])


def _check_image_rejection(case):
    with patch.object(cli, "_run_antigravity_process") as run:
        with case.assertRaisesRegex(cli.JevError, "只接收文字"):
            cli.chat("antigravity", "系统", ["合成样例"], image_bytes=b"image")
        run.assert_not_called()


def _check_stalled_process(case, tmp_path, cancel):
    marker = tmp_path / "started"
    cmd = [sys.executable, "-c",
           "from pathlib import Path; import time; Path('started').touch(); time.sleep(30)"]
    start = time.monotonic()
    expected = cli.JevError if cancel else subprocess.TimeoutExpired
    with case.assertRaises(expected):
        cli._run_antigravity_process(
            cmd, cwd=tmp_path, env=dict(os.environ), timeout=3 if cancel else 0.75,
            stdin=b" " * 512_000, cancelled=marker.exists if cancel else None,
        )
    assert marker.exists()
    assert time.monotonic() - start < 4


class AntigravityTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows 安装目录")
    def test_detects_official_native_exe_without_path_update(self):
        with tempfile.TemporaryDirectory() as directory:
            _check_native_exe(self, Path(directory))

    def test_login_status_uses_cli_exit_code(self):
        for args in (
            (0, b"", "signed_in"),
            (1, b"Not logged in", "signed_out"),
            (1, b"unknown flag: --status", "unverified"),
            (2, b"credential manager unavailable", "unverified"),
        ):
            with self.subTest(args=args):
                _check_login_status(*args)

    def test_install_only_and_unsuccessful_probe_are_not_signed_in(self):
        _check_install_only_and_unsuccessful_probe()

    def test_installed_only_antigravity_does_not_replace_a_cli(self):
        _check_auto_selection()

    @unittest.skipUnless(sys.platform == "win32", "Windows 登录终端")
    def test_login_launches_native_cli_in_new_console(self):
        _check_login_console()

    def test_chat_uses_a_fresh_text_only_session_and_strips_the_result_envelope(self):
        _check_isolated_chat()

    def test_chat_handles_cli_errors(self):
        for args in (
            (0, b"garbled", b"", "返回格式异常"),
            (0, _result() + b"\n" + _result(), b"", "返回格式异常"),
            (1, _result(), b"", "未返回有效内容"),
            (1, _result("ERROR", "", error="authentication required"), b"", "需要登录"),
            (1, _result("ERROR", "", error="unknown model"), b"", "不支持所选模型"),
            (1, b"", b"unknown flag: --sandbox", "版本不支持"),
            (1, _result("INTERRUPTED", ""), b"", "起草已取消"),
        ):
            with self.subTest(args=args):
                _check_cli_error(self, *args)

    def test_chat_rejects_images_without_starting_a_process(self):
        _check_image_rejection(self)

    def test_chat_never_passes_a_prompt_without_verified_sign_in(self):
        for diagnostic, message in (
            (b"Not signed in", "需要登录"),
            (b"unknown flag: --status", "无法确认"),
        ):
            with self.subTest(diagnostic=diagnostic), \
                 patch.object(cli, "resolve_executable", return_value="agy.exe"), \
                 patch.object(cli, "_run_antigravity_process", return_value=(1, b"", diagnostic)) as process:
                with self.assertRaisesRegex(cli.JevError, message):
                    cli.chat("antigravity", "系统", ["合成样例"])
                process.assert_called_once()
                self.assertEqual(process.call_args.args[0][-2:], ["login", "--status"])
                self.assertNotIn("stdin", process.call_args.kwargs)

    def test_process_timeout_and_cancellation_even_when_child_ignores_large_stdin(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel), tempfile.TemporaryDirectory() as directory:
                _check_stalled_process(self, Path(directory), cancel)


if __name__ == "__main__":
    unittest.main()
