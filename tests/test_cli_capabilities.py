import base64
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from core import cli_agents as cli


class CliCapabilitiesTest(unittest.TestCase):
    def test_capabilities_match_the_available_transports(self):
        self.assertEqual({agent for agent in cli.CLI_AGENTS if cli.supports_vision(agent)}, {"codex", "claude"})
        self.assertEqual({agent for agent in cli.CLI_AGENTS if cli.supports_thinking(agent)},
                         {"codex", "claude", "antigravity", "kimi"})
        self.assertFalse(cli.supports_vision("unknown"))
        self.assertFalse(cli.supports_thinking("unknown"))

    def test_unsupported_images_are_rejected_before_resolving_the_executable(self):
        for agent in ("gemini", "qwen", "opencode", "kimi", "antigravity"):
            with self.subTest(agent=agent), patch.object(cli, "resolve_executable") as resolve:
                with self.assertRaisesRegex(cli.JevError, "只接收文字"):
                    cli.chat(agent, "系统", ["合成内容"], image_bytes=b"image")
                resolve.assert_not_called()

    def test_codex_does_not_send_a_text_only_request_when_writing_an_image_fails(self):
        open_descriptor = os.fdopen

        @contextmanager
        def broken_image_file(descriptor, mode):
            with open_descriptor(descriptor, mode) as stream:
                original_write = stream.write

                def write(data):
                    original_write(data[:2])
                    raise OSError("simulated disk error")

                with patch.object(stream, "write", side_effect=write):
                    yield stream

        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "image.jpg"
            descriptor = os.open(image, os.O_CREAT | os.O_WRONLY)
            with patch.object(cli, "resolve_executable", return_value="codex"), \
                 patch.object(cli, "_codex_npm_launch", return_value=("codex", {})), \
                 patch.object(cli.tempfile, "mkstemp", return_value=(descriptor, str(image))), \
                 patch.object(cli.os, "fdopen", side_effect=broken_image_file), \
                 patch.object(cli.os, "close", wraps=os.close) as close, \
                 patch.object(cli.subprocess, "Popen") as start:
                with self.assertRaisesRegex(cli.VisionUnavailable, "无法写入 Codex CLI 临时图片"):
                    cli.chat("codex", "系统", ["合成内容"], image_bytes=b"image")
                start.assert_not_called()
                close.assert_not_called()
                self.assertFalse(image.exists())

    def test_claude_sends_the_image_in_stdin_and_cleans_the_cli_cache(self):
        answer = '["合成建议"]'
        image = b"synthetic image"
        result = (json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": answer})
                  + "\n").encode("utf-8")
        for thinking in (False, True):
            with self.subTest(thinking=thinking):
                workspace = self._run_claude_image(thinking, image, result, answer)
                self.assertFalse(workspace.exists())

    def _run_claude_image(self, thinking, image, result, answer):
        def generate(command, *, cwd, env, stdin, timeout, cancelled):
            self.assertEqual(env["CLAUDE_CODE_TMPDIR"], str(cwd))
            self.assertEqual(env["CLAUDE_CODE_DEBUG_LOGS_DIR"], str(cwd))
            self.assertNotIn("CLAUDE_CODE_EFFORT_LEVEL", env)
            (cwd / "synthetic-cache.jpg").write_bytes(image)
            self.assertIn("--safe-mode", command)
            self.assertIn("--no-session-persistence", command)
            self.assertIn("--strict-mcp-config", command)
            self.assertEqual(command[command.index("--disallowedTools") + 1], "*")
            self.assertEqual(command[command.index("--effort") + 1], "high" if thinking else "low")
            self.assertEqual(command[command.index("--model") + 1], "test-model")
            self.assertNotIn("合成内容", command)
            request = json.loads(stdin)
            self.assertEqual(request["type"], "user")
            text, attachment = request["message"]["content"]
            self.assertIn("合成内容", text["text"])
            self.assertEqual(attachment["type"], "image")
            self.assertEqual(attachment["source"]["media_type"], "image/jpeg")
            self.assertEqual(base64.b64decode(attachment["source"]["data"]), image)
            return 0, result, b""

        def invoke(*args, **kwargs):
            if args[0][1:] == ["--version"]:
                return 0, b"2.1.275 (Claude Code)\n", b""
            return generate(*args, **kwargs)

        with patch.object(cli, "resolve_executable", return_value="claude"), \
             patch.object(cli, "_env_with_system_proxy", return_value={"CLAUDE_CODE_EFFORT_LEVEL": "max"}), \
             patch.object(cli, "_run_cli_bytes", side_effect=invoke) as run:
            self.assertEqual(cli.chat("claude", "系统", ["合成内容"], model="test-model",
                                      thinking=thinking, image_bytes=image), answer)
        self.assertEqual(run.call_count, 2)
        return run.call_args.kwargs["cwd"]

    def test_claude_refuses_older_versions_and_cleans_after_timeout(self):
        version = (0, b"2.1.275 (Claude Code)\n", b"")
        for replies, error_type, error, calls in (
            ([(0, b"2.1.274 (Claude Code)\n", b"")], cli.VisionUnavailable, "2.1.275", 1),
            ([subprocess.TimeoutExpired("claude --version", 5)], cli.VisionUnavailable, "2.1.275", 1),
            ([version, subprocess.TimeoutExpired("claude", 25)], cli.JevError, "响应超时", 2),
            ([version, (1, b'{}', b'private-image-data')], cli.JevError, "看图请求失败", 2),
        ):
            with self.subTest(error=error), patch.object(cli, "resolve_executable", return_value="claude"), \
                 patch.object(cli, "_run_cli_bytes", side_effect=replies) as run:
                with self.assertRaisesRegex(error_type, error) as failure:
                    cli.chat("claude", "系统", ["合成内容"], image_bytes=b"image")
                self.assertNotIn("private-image-data", str(failure.exception))
                self.assertEqual(run.call_count, calls)
                self.assertFalse(run.call_args.kwargs["cwd"].exists())

    def test_kimi_controls_thinking_without_exposing_its_agent_tools(self):
        for thinking in (False, True):
            def run(command, *, stdin_text, timeout, env, cwd):
                expected = "--thinking" if thinking else "--no-thinking"
                other = "--no-thinking" if thinking else "--thinking"
                self.assertIn(expected, command)
                self.assertNotIn(other, command)
                self.assertIn("--final-message-only", command)
                self.assertIn("合成内容", stdin_text)
                self.assertNotIn("合成内容", str(command))
                agent = Path(command[command.index("--agent-file") + 1])
                self.assertIn("tools: []", agent.read_text(encoding="utf-8"))
                self.assertEqual(agent.parent, Path(cwd))
                mcp = Path(command[command.index("--mcp-config-file") + 1])
                self.assertEqual(json.loads(mcp.read_text(encoding="utf-8")), {"mcpServers": {}})
                skills = Path(command[command.index("--skills-dir") + 1])
                self.assertEqual(list(skills.iterdir()), [])
                return 0, '["合成建议"]', ""

            with self.subTest(thinking=thinking), patch.object(cli, "resolve_executable", return_value="kimi"), \
                 patch.object(cli, "_run_cli_process", side_effect=run) as start:
                self.assertEqual(cli.chat("kimi", "系统", ["合成内容"], thinking=thinking), '["合成建议"]')
                self.assertFalse(Path(start.call_args.kwargs["cwd"]).exists())


if __name__ == "__main__":
    unittest.main()
