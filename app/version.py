# -*- coding: utf-8 -*-
"""源码沿用最近的正式标签，发布流水线在打包前用构建版本覆盖此文件。"""
import re
import subprocess
from pathlib import Path


def _source_version() -> str:
    root = Path(__file__).resolve().parents[1]
    if (root / ".git").exists():
        try:
            tag = subprocess.check_output(
                ["git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "--exclude", "v*-*"],
                cwd=root, stderr=subprocess.DEVNULL, timeout=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).strip()
            if re.fullmatch(rb"v\d+\.\d+\.\d+", tag):
                return tag[1:].decode("ascii") + "-dev"
        except (OSError, subprocess.SubprocessError):
            pass
    # 源码压缩包没有 Git 元数据，使用发布基准检查后续正式版。
    return "0.4.0-dev"


VERSION = _source_version()
