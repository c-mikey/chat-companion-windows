import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import cli_agents as cli


class CodexNpmLaunchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="jev-cli-test-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        home = root / "user"
        npm = home / "AppData" / "Roaming" / "npm"
        self.shim = npm / "codex.cmd"
        self.package = npm / "node_modules" / "@openai" / "codex"
        self.launcher = self.package / "bin" / "codex.js"
        platform = self.package / "node_modules" / "@openai" / "codex-win32-x64"
        self.native = platform / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
        self.platform_manifest = platform / "package.json"
        self.cwd = root / "runtime"
        self.cwd.mkdir()
        program_files = root / "Program Files"
        self.node = program_files / "nodejs" / "node.exe"

        shim_bytes = b"npm cmd fixture"
        launcher_bytes = b"codex npm launcher fixture"
        pe_header = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"
        for file, content in (
            (self.shim, shim_bytes), (self.launcher, launcher_bytes),
            (self.node, pe_header), (self.native, pe_header),
        ):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
        (self.package / "package.json").write_text(json.dumps({
            "name": "@openai/codex", "version": "0.180.0",
            "bin": {"codex": "bin/codex.js"},
            "optionalDependencies": {"@openai/codex-win32-x64": "npm:@openai/codex@0.180.0-win32-x64"},
        }), encoding="utf-8")
        self.platform_manifest.write_text(json.dumps({
            "name": "@openai/codex", "version": "0.180.0-win32-x64", "os": ["win32"], "cpu": ["x64"],
        }), encoding="utf-8")
        self.env = {
            "PROGRAMFILES": str(program_files), "PATH": str(self.node.parent),
            "HTTPS_PROXY": "http://local-proxy.invalid", "CODEX_MANAGED_BY_BUN": "1",
            "CODEX_MANAGED_BY_NPM": "old", "CODEX_MANAGED_PACKAGE_ROOT": "old",
            "OSC7577_TOKEN": "synthetic", "PROGRAM_RESUME_TOKEN": "synthetic",
        }
        for patcher in (
            patch.dict(os.environ, {"CODEX_HOME": str(self.cwd)}),
            patch.object(cli.sys, "platform", "win32"),
            patch.object(cli.Path, "home", return_value=home),
            patch.object(cli.shutil, "which", return_value=str(self.node)),
            patch.object(cli, "_CODEX_NPM_SHIM_SHA256", hashlib.sha256(shim_bytes).hexdigest()),
            patch.object(cli, "_CODEX_NPM_LAUNCHER_SHA256", hashlib.sha256(launcher_bytes).hexdigest()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_native_launch_keeps_wrapper_environment(self):
        exe, env = cli._codex_npm_launch(str(self.shim), self.env, str(self.cwd))
        self.assertEqual(exe, str(self.native))
        self.assertEqual(env, {
            "PROGRAMFILES": self.env["PROGRAMFILES"], "PATH": self.env["PATH"],
            "HTTPS_PROXY": self.env["HTTPS_PROXY"], "CODEX_MANAGED_BY_NPM": "1",
            "CODEX_MANAGED_PACKAGE_ROOT": str(self.package),
        })
        self.assertEqual(self.env["CODEX_MANAGED_BY_NPM"], "old")

    def test_unrecognized_sources_fall_back(self):
        for candidate in (self.cwd / self.shim.name, self.native):
            with self.subTest(candidate=candidate):
                launch = cli._codex_npm_launch(str(candidate), self.env, str(self.cwd))
                self.assertEqual(launch, (str(candidate), self.env))

    def test_custom_node_context_falls_back(self):
        for env in (
            {**self.env, "NODE_OPTIONS": "--synthetic"},
            {**self.env, "PATH": "relative" + os.pathsep + self.env["PATH"]},
        ):
            with self.subTest(env=env):
                self.assertEqual(cli._codex_npm_launch(str(self.shim), env, str(self.cwd)), (str(self.shim), env))
        (self.cwd / "node.EXE").touch()
        self.assertEqual(cli._codex_npm_launch(str(self.shim), self.env, str(self.cwd)), (str(self.shim), self.env))

    def test_replaced_installation_components_fall_back(self):
        for component in (self.shim, self.launcher, self.platform_manifest, self.native):
            with self.subTest(component=component):
                original = component.read_bytes()
                component.write_bytes(b"unrecognized")
                try:
                    result = cli._codex_npm_launch(str(self.shim), self.env, str(self.cwd))
                    self.assertEqual(result, (str(self.shim), self.env))
                finally:
                    component.write_bytes(original)

    def test_redirected_native_executable_falls_back(self):
        resolve = Path.resolve

        def redirect(path, *args, **kwargs):
            if path == self.native:
                return self.cwd / path.name
            return resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", new=redirect):
            launch = cli._codex_npm_launch(str(self.shim), self.env, str(self.cwd))
        self.assertEqual(launch, (str(self.shim), self.env))

    def test_initial_speed_only_recognizes_explicit_fast_selection(self):
        config = self.cwd / "config.toml"
        self.assertEqual(cli.codex_config_speed(), "standard")
        for content, expected in (
            ('[features]\nfast_mode = true', "standard"),
            ('[profiles.other]\nservice_tier = "fast"', "standard"),
            ('service_tier = "fast"\n[features]\nfast_mode = false', "standard"),
            ('service_tier = "priority"', "fast"),
            ('service_tier = "fast"', "fast"),
            ('service_tier = ', None),
        ):
            config.write_text(content, encoding="utf-8-sig")
            self.assertEqual(cli.codex_config_speed(), expected)

    def test_codex_speed_precedence_preserves_isolation_and_reasoning(self):
        config = self.cwd / "config.toml"
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": '["一","二","三"]'}}
        for pref, global_speed, thinking, fast in (
            ("fast", "fast", False, True), ("standard", "default", False, False),
            ("standard", "fast", True, False), ("fast", "default", True, True),
        ):
            text = f'service_tier = "{global_speed}"\nnotify = ["do-not-import"]'
            config.write_text(text, encoding="utf-8")
            proc = Mock(stdout=io.BytesIO(json.dumps(event).encode()), stderr=io.BytesIO())
            proc.poll.return_value = 0
            with patch.object(cli, "codex_config_speed", side_effect=AssertionError("global speed read")), \
                 patch.object(cli, "resolve_executable", return_value=str(self.shim)), \
                 patch.object(cli.subprocess, "Popen", return_value=proc) as start:
                cli.chat("codex", "测试", ["测试"], thinking=thinking, codex_speed=pref)
            args = start.call_args.args[0]
            self.assertEqual("--service-tier" in args, fast)
            if fast:
                self.assertEqual(args[args.index("--service-tier") + 1], "fast")
            self.assertEqual(args[args.index("--effort") + 1], "high" if thinking else "low")
            self.assertIn("--ignore-user-config", args)
            self.assertNotIn("do-not-import", str(args))
            self.assertEqual(config.read_text(encoding="utf-8"), text)

    def test_other_cli_commands_never_receive_codex_tier(self):
        for aid in set(cli.CLI_AGENTS) - {"codex"}:
            runner = "_run_antigravity_process" if aid == "antigravity" else "_run_cli_process"
            answer = (0, '["一","二","三"]', "")
            if aid == "antigravity":
                result = {"event": "result", "result": {"status": "SUCCESS", "response": answer[1]}}
                answer = (0, json.dumps(result).encode(), b"")
            with self.subTest(agent=aid), patch.object(cli, "resolve_executable", return_value=aid), \
                 patch.object(cli, "_probe_antigravity_auth", return_value="signed_in"), \
                 patch.object(cli, runner, return_value=answer) as run:
                cli.chat(aid, "系统", ["测试"], codex_speed="fast")
                self.assertNotIn("--service-tier", run.call_args.args[0])

    def test_chat_sends_same_prompt_and_flags_through_either_program(self):
        captured = []
        answer = '[{"suggestion":"synthetic"}]'
        event = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": answer}})

        def spawn(args, **kwargs):
            image = Path(args[args.index("-i") + 1])
            self.assertEqual(image.read_bytes(), b"synthetic image")
            proc = Mock(stdin=Mock(), stdout=io.BytesIO(event.encode() + b"\n"), stderr=io.BytesIO())
            proc.poll.return_value = 0
            captured.append((args, kwargs, proc.stdin, image))
            return proc

        with patch.object(cli, "resolve_executable", return_value=str(self.shim)), patch.object(
            cli.tempfile, "gettempdir", return_value=str(self.cwd),
        ), patch.object(cli, "_env_with_system_proxy", return_value=self.env), patch.object(
            cli.subprocess, "Popen", side_effect=spawn,
        ):
            chat_args = ("codex", "系统\n规则", ["测试文本"])
            chat_options = {"model": "test-model", "thinking": True, "image_bytes": b"synthetic image"}
            self.assertEqual(cli.chat(*chat_args, **chat_options), answer)
            self.launcher.write_bytes(b"unrecognized launcher")
            self.assertEqual(cli.chat(*chat_args, **chat_options), answer)

        self.assertEqual([args[0] for args, _, _, _ in captured], [str(self.native), str(self.shim)])
        expected_options = [
            "exec", "--ignore-user-config", "-c", "features.respect_system_proxy=true", "-c", 'approval_policy="never"',
            "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only", "--color", "never", "--effort", "high",
            "--json", "-i", "<image>", "-m", "test-model", "-",
        ]
        for args, kwargs, stdin, image in captured:
            self.assertEqual([arg if arg != str(image) else "<image>" for arg in args[1:]], expected_options)
            self.assertEqual(kwargs["cwd"], str(self.cwd))
            stdin.write.assert_called_once_with(cli._build_full_prompt("系统\n规则", ["测试文本"]).encode())
            stdin.close.assert_called_once_with()
            self.assertFalse(image.exists())

    def test_failed_native_start_falls_back_before_submitting_prompt(self):
        answer = '["一","二","三"]'
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": answer}}
        proc = Mock(stdout=io.BytesIO(json.dumps(event).encode()), stderr=io.BytesIO())
        proc.poll.return_value = 0
        with patch.object(cli, "resolve_executable", return_value=str(self.shim)), \
             patch.object(cli.tempfile, "gettempdir", return_value=str(self.cwd)), \
             patch.object(cli, "_env_with_system_proxy", return_value=self.env), \
             patch.object(cli.subprocess, "Popen", side_effect=[FileNotFoundError(), proc]) as popen:
            self.assertEqual(cli.chat("codex", "系统", ["问题"]), answer)
        calls = popen.call_args_list
        self.assertEqual([c.args[0][0] for c in calls], [str(self.native), str(self.shim)])
        self.assertEqual(calls[0].args[0][1:], calls[1].args[0][1:])
        args = calls[1].args[0]
        self.assertEqual(args[args.index("--effort") + 1], "low")
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--ephemeral", args)
        proc.stdin.write.assert_called_once()

    def test_stale_request_reclaims_only_its_own_process(self):
        proc = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(), stderr=io.BytesIO())
        cancelled = threading.Event()
        with patch.object(cli, "resolve_executable", return_value="synthetic"), \
             patch.object(cli.subprocess, "Popen", return_value=proc) as start, \
             patch.object(cli, "_kill_proc_tree") as kill:
            cancelled.set()
            with self.assertRaises(cli.JevError):
                cli.chat("codex", "测试", ["已取消"], cancelled=cancelled.is_set)
            start.assert_not_called()
            cancelled.clear()
            proc.stdin.write = Mock(side_effect=lambda data: cancelled.set())
            with self.assertRaisesRegex(cli.JevError, "取消"):
                cli.chat("codex", "测试", ["已过期"], cancelled=cancelled.is_set)
            kill.assert_called_once_with(proc)
            self.assertTrue(proc.stdin.closed and proc.stdout.closed and proc.stderr.closed)

    def test_text_is_available_while_slow_process_is_reaped(self):
        answer = '["一","二","三"]'
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": answer,
                                                     "phase": "final_answer"}}
        proc = Mock(stdout=io.BytesIO((json.dumps(event) + "\n").encode()), stderr=io.BytesIO())
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("synthetic", 0.05), 0]
        started, release, finished = threading.Event(), threading.Event(), threading.Event()

        def cleanup(_):
            started.set()
            release.wait(2)
            finished.set()

        with patch.object(cli, "resolve_executable", return_value="synthetic"), \
             patch.object(cli.subprocess, "Popen", return_value=proc), \
             patch.object(cli, "_kill_proc_tree", side_effect=cleanup):
            try:
                self.assertEqual(cli.chat("codex", "系统", ["问题"]), answer)
                self.assertTrue(started.wait(1))
                self.assertFalse(finished.is_set())
            finally:
                release.set()
            self.assertTrue(finished.wait(1))


if __name__ == "__main__":
    unittest.main()
