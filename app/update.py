# -*- coding: utf-8 -*-
"""查 GitHub 最新 Release，只拿版本号和链接。离线/限流/GFW 一律返回 None，绝不抛异常、绝不重试。
支持自定义 GitHub 仓库（owner/repo），方便二次开发或开源魔改版指向自己的发布源。"""
from __future__ import annotations

import json
import re
import urllib.request

_DEFAULT_REPO = "c-mikey/chat-companion-windows"
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def parse_version(v: str) -> tuple[int, ...] | None:
    """Parse numeric versions only, including remote release tags."""
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", v):
        return None
    return tuple(int(s) for s in v.split("."))


def parse_current_version(v: str) -> tuple[int, ...] | None:
    """Compare source development versions by their valid release baseline."""
    if isinstance(v, str) and v.endswith("-dev"):
        base = v[:-4]
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", base):
            return None
        parsed = parse_version(base)
        return parsed if parsed and any(parsed) else None
    return parse_version(v)


def _comparable_version(v: tuple[int, ...]) -> tuple[int, ...]:
    # Treat 1.2 and 1.2.0 as the same version.
    end = len(v)
    while end > 1 and v[end - 1] == 0:
        end -= 1
    return v[:end]


def valid_repo(repo: str) -> bool:
    return bool(_REPO_RE.fullmatch(repo)) and all(part not in (".", "..") for part in repo.split("/"))


def _api_url(repo: str | None) -> str | None:
    target = _DEFAULT_REPO if repo is None else str(repo).strip()
    if not valid_repo(target):
        return None
    return f"https://api.github.com/repos/{target}/releases/latest"


def check_latest(current: str, timeout=6, repo: str | None = None) -> tuple[str, str] | None:
    """Return a strictly newer release, or None if unavailable."""
    cur = parse_current_version(current)
    api = _api_url(repo)
    if cur is None or api is None:
        return None
    try:
        req = urllib.request.Request(api, headers={
            "User-Agent": f"jev-chat-windows/{current}",
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        tag = str(data.get("tag_name") or "")
        tag = tag[1:] if tag.startswith("v") else tag
        url = str(data.get("html_url") or "")
        latest = parse_version(tag)
        if latest is None or not url or _comparable_version(latest) <= _comparable_version(cur):
            return None
        return tag, url
    except Exception:
        return None


if __name__ == "__main__":
    # 自测：不碰网络，monkeypatch urlopen。跑法：python -m app.update
    from io import BytesIO
    from unittest.mock import patch

    def _fake(payload):
        def _open(*a, **k):
            return BytesIO(json.dumps(payload).encode())
        return _open

    def _boom(*a, **k):
        raise OSError("offline")

    assert parse_version("1.2.3") == (1, 2, 3)
    assert parse_version("0.0.0-dev") is None
    assert parse_version("dev") is None
    assert _api_url("my-org/my-jev") == "https://api.github.com/repos/my-org/my-jev/releases/latest"
    assert _api_url("") is None
    assert _api_url("not a repo") is None

    with patch("urllib.request.urlopen", _fake({"tag_name": "v9.9.9", "html_url": "https://x/release"})):
        assert check_latest("1.0.0") == ("9.9.9", "https://x/release")  # 新版本 → 元组
        assert check_latest("1.0.0", repo="my-org/my-jev") == ("9.9.9", "https://x/release")

    with patch("urllib.request.urlopen", _fake({"tag_name": "v1.0.0", "html_url": "https://x/release"})):
        assert check_latest("1.0.0") is None  # 同版本 → None
        assert check_latest("1.5.0") is None  # 比 latest 还新（本地跑的开发分支）→ None

    with patch("urllib.request.urlopen", _boom):
        assert check_latest("1.0.0") is None  # 网络错误 → None

    with patch("urllib.request.urlopen", _boom):
        assert check_latest("0.0.0-dev") is None  # 开发版：根本不该走到 urlopen，_boom 也证明了这点
        assert check_latest("1.0.0", repo="") is None  # 空仓库也不发请求

    print("app/update.py 自测通过")
