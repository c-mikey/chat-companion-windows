# -*- coding: utf-8 -*-
"""设置持久化。key 硬约束（docs/KICKOFF.md #6）：只进环境变量，绝不落文件；其余设置落 config.json。

key 的持久化走 Windows 用户环境变量（注册表 HKCU\\Environment，跟 setx 写的是同一个地方）。
全程只有两把：判断 JEV_API_KEY、起草 LLM_API_KEY，跟选哪家来源无关。
读的时候先看进程环境，没有就直接读注册表——IDE 启动时把环境快照拿走了，之后再 Run 继承的还是旧环境，
只靠 os.environ 会「保存了下次打开还是没有」。"""
from __future__ import annotations

import ctypes
import json
import os
import sys  # 只为下面这一处：打包后 __file__ 指向临时解包目录，config.json 得放在 exe 旁边才存得住
import tempfile
import unicodedata
from threading import Lock

from app.chat_titles import saved_title
from core.providers import CUSTOM, DRAFT_PROVIDERS, JEV_ENV, JEV_PROVIDERS, LEGACY, LLM_ENV

_ROOT = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
         else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CONFIG = os.path.join(_ROOT, "config.json")
_CONFIG_IO_LOCK = Lock()
MOMENTS_TITLE = "朋友圈"
_DEFAULT_RELATIONSHIP = "friends"
_DEFAULT_CONTEXT = 15  # 群聊语境需要略宽的上下文窗口（3~30）

RELATIONSHIP_PRESETS: tuple[tuple[str, str], ...] = (
    ("恋人", "romantic partners"),
    ("朋友", "friends"),
    ("群友", "群友"),
    ("同事", "colleagues"),
    ("客户", "客户"),
    ("家人", "family"),
)
_REL_LABEL_MAP = {val: label for label, val in RELATIONSHIP_PRESETS}


def relationship_label(value: str | None) -> str:
    """将存储的关系值转成界面展示的友好中文名。"""
    s = str(value or "").strip()
    if not s:
        return _REL_LABEL_MAP.get(_DEFAULT_RELATIONSHIP, "朋友")
    return _REL_LABEL_MAP.get(s, s)
_DEFAULT_JEV = "openrouter"
_DEFAULT_DRAFT = "deepseek"
_DEFAULT_THEME = "light"
_DEFAULT_UPDATE_REPO = "c-mikey/chat-companion-windows"
_DEFAULT_COLLECTED_DIR = os.path.join(os.path.expanduser("~"), "JevChat-collected")
_CHAT_ROSTER_PAIRS = (("sync_chats", "muted_sync_chats"), ("enabled_reply_chats", "muted_reply_chats"))


def _load_config() -> dict:
    try:
        with _CONFIG_IO_LOCK, open(_CONFIG, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise ValueError("本机设置文件格式有误，无法保存。") from exc
    if not isinstance(data, dict):
        raise ValueError("本机设置文件格式有误，无法保存。")
    return data


def _write_config(data: dict) -> None:
    directory = os.path.dirname(os.path.abspath(_CONFIG))
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", errors="backslashreplace", dir=directory,
                                         prefix=os.path.basename(_CONFIG) + ".", suffix=".tmp", delete=False) as f:
            tmp = f.name
            json.dump(data, f, ensure_ascii=False, indent=2)
        with _CONFIG_IO_LOCK:
            os.replace(tmp, _CONFIG)
        tmp = None
    finally:
        if tmp is not None:
            os.unlink(tmp)


def _read(name: str, default=None):
    """读 config.json 里的一个字段；每次都重新读文件，改设置不用重启进程。"""
    try:
        value = _load_config().get(name)
    except (OSError, ValueError):
        return default
    return default if value is None else value


def chat_aliases() -> dict[str, str]:
    """只使用本机明确确认的全名对应关系，禁止串联、循环或映射到朋友圈。"""
    return _chat_aliases(_read("chat_aliases"))


def _chat_aliases(raw) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    pairs = {saved_title(k): saved_title(v) for k, v in raw.items() if isinstance(v, str)}
    return {k: v for k, v in pairs.items()
            if k and v and MOMENTS_TITLE not in (k, v) and v not in pairs}


def resolve_title(title: str | None, aliases: dict[str, str] | None = None) -> str:
    name = saved_title(title)
    if not name or name == MOMENTS_TITLE:
        return name
    if aliases is None:
        aliases = chat_aliases()
    return aliases.get(name, name)


def conversation_name(title: str | None) -> str:
    """挂耳也用标题标识朋友圈，只有普通对话才有会话名。"""
    name = resolve_title(title)
    return "" if name == MOMENTS_TITLE else name


def _chat_names(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    aliases = chat_aliases()
    names = (resolve_title(item, aliases) for item in raw)
    return list(dict.fromkeys(name for name in names if name and name != MOMENTS_TITLE))


def relationship() -> str:
    return str(_read("relationship") or _DEFAULT_RELATIONSHIP)


def chat_relationships() -> dict[str, str]:
    """按会话记住的专属对话关系映射：{会话名: 关系值}。"""
    return _relationships(_read("chat_relationships", {}))


def _relationships(raw, aliases: dict[str, str] | None = None) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    if aliases is None:
        aliases = chat_aliases()
    out: dict[str, str] = {}
    for k, v in raw.items():
        ks, vs = resolve_title(k, aliases), str(v or "").strip()
        if ks and vs and (ks not in out or ks == k):
            out[ks] = vs
    return out


class ChatNameConflict(ValueError):
    """目标正式名称已存在，需要确认合并。"""


def _checked_chat_name(value: str, *, strict: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError("请输入会话名。")
    if strict and any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} and char not in "\u200c\u200d"
                      for char in value):
        raise ValueError("会话名不能包含换行或控制字符。")
    name = value.strip()
    saved = saved_title(name)
    if not saved or saved in (MOMENTS_TITLE, "当前会话"):
        raise ValueError("请输入普通会话的完整名称。")
    if strict and saved != name:
        raise ValueError("请去掉识别出的群人数和搜索图标，填写完整会话名。")
    return saved


def _rename_roster(raw: list, names: list[str], old: str, new: str, keep: str) -> list:
    result = []
    added = False
    for item, name in zip(raw, names):
        if name in (old, new):
            if name == keep and not added:
                result.append(new)
                added = True
        else:
            result.append(item)
    return result


def correct_chat_name(old: str, new: str, *, merge: bool = False) -> str:
    """修正本机正式会话名，并在一次保存中迁移该会话的设置。"""
    old, new = _checked_chat_name(old), _checked_chat_name(new, strict=True)
    if old == new:
        raise ValueError("新会话名和当前名称相同。")

    data = _load_config()
    raw_aliases = data.get("chat_aliases")
    if raw_aliases is not None and not isinstance(raw_aliases, dict):
        raise ValueError("本机旧名设置格式有误，无法更正。")
    aliases = _chat_aliases(raw_aliases)
    if old in aliases:
        raise ValueError(f"会话名已改为“{aliases[old]}”，请刷新后重试。")
    if new in aliases and aliases[new] != old:
        raise ValueError(f"“{new}”是另一个会话的旧名，请使用它的正式名称“{aliases[new]}”。")

    rosters = {key: data.get(key) for pair in _CHAT_ROSTER_PAIRS for key in pair}
    names = {key: [resolve_title(item, aliases) for item in raw] if isinstance(raw, list) else []
             for key, raw in rosters.items()}
    raw_relationships = data.get("chat_relationships")
    relationship_names = ({key: resolve_title(key, aliases) for key in raw_relationships}
                          if isinstance(raw_relationships, dict) else {})
    target_exists = (new in aliases.values() or any(new in roster for roster in names.values())
                     or new in relationship_names.values())
    if target_exists and merge is not True:
        raise ChatNameConflict(f"会话“{new}”已存在，请确认合并。")

    for pair in _CHAT_ROSTER_PAIRS:
        keep = new if any(new in names[key] for key in pair) else old
        for key in pair:
            if old in names[key] or new in names[key]:
                data[key] = _rename_roster(rosters[key], names[key], old, new, keep)

    if old in relationship_names.values() or new in relationship_names.values():
        relationships = _relationships(raw_relationships, aliases)
        relationship = relationships.get(new) or relationships.get(old)
        data["chat_relationships"] = {key: value for key, value in raw_relationships.items()
                                      if relationship_names[key] not in (old, new)}
        if relationship:
            data["chat_relationships"][new] = relationship

    renamed = {alias: new for alias, name in aliases.items() if name == old and alias != new}
    renamed[old] = new
    affected = renamed.keys() | {new}
    stored = {alias: name for alias, name in (raw_aliases or {}).items() if saved_title(alias) not in affected}
    stored.update(renamed)
    expected = {alias: name for alias, name in aliases.items() if alias not in affected}
    expected.update(renamed)
    if _chat_aliases(stored) != expected:
        raise ValueError("本机旧名设置有冲突，无法更正。")
    data["chat_aliases"] = stored
    _write_config(data)
    return new


def has_chat_relationship(chat_name: str | None) -> bool:
    title = resolve_title(chat_name)
    return bool(title) and title in chat_relationships()


def relationship_for(chat_name: str | None) -> str:
    """读取指定会话生效的关系：优先返回该会话记住的专属关系，未设则回退全局默认关系。"""
    title = resolve_title(chat_name)
    if title:
        per = chat_relationships().get(title)
        if per:
            return per
    return relationship()


def set_chat_relationship(chat_name: str, rel: str | None) -> dict[str, str]:
    """按会话记住或清除专属关系，立即落盘至 config.json。"""
    title = resolve_title(chat_name)
    cur = chat_relationships()
    if not title:
        return cur
    val = str(rel or "").strip()
    if val:
        cur[title] = val
    else:
        cur.pop(title, None)
    save(chat_relationships_map=cur)
    return cur


def context() -> int:
    """参考上下文条数：起草和判断各看最近多少条消息。3~30，缺失/脏数据一律退默认值。"""
    try:
        n = int(_read("context", _DEFAULT_CONTEXT))
    except (TypeError, ValueError):
        return _DEFAULT_CONTEXT
    return max(3, min(30, n))


def style() -> str:
    """用户自己描述的说话风格（可选，自由文本），只喂给起草模型。默认空 = 只照着最近的消息模仿。"""
    return str(_read("style") or "")


def language() -> str:
    """配置中选择的界面语言；启动环境变量的覆盖由 i18n 处理。"""
    return str(_read("lang") or "zh").strip().lower()


def theme() -> str:
    """外观主题：light（浅色）、dark（深色）或 auto（跟随聊天窗底色自动切换）。"""
    v = str(_read("theme") or _DEFAULT_THEME).strip().lower()
    return v if v in ("light", "dark", "auto") else _DEFAULT_THEME


def set_theme(mode: str) -> None:
    m = str(mode or "").strip().lower()
    mode = m if m in ("light", "dark", "auto") else _DEFAULT_THEME
    save(theme_text=mode)


def default_collected_dir() -> str:
    return _DEFAULT_COLLECTED_DIR


def collected_dir() -> str:
    """MIBO 收集落盘目录（支持自定义，留空回退 %USERPROFILE%\\JevChat-collected）。"""
    raw = str(_read("collected_dir") or "").strip()
    return raw or _DEFAULT_COLLECTED_DIR


def glow_border() -> bool:
    """是否在微信窗口外缘绘制 1.5px 蓝紫渐变细框（默认开）。"""
    return bool(_read("glow_border", True))


def group_noise_filter() -> bool:
    """群聊噪点过滤：纯表情/单字/笑声等不冲掉已有合理建议（但照常同步给 MIBO）。默认开。"""
    return bool(_read("group_noise_filter", True))


def protect_pending_reply() -> bool:
    """待发保护：群聊已有合理建议正在展示时，新消息只提示刷新而不粗暴冲掉当前文案。默认开。"""
    return bool(_read("protect_pending_reply", True))


def persona_learning() -> bool:
    """实时口吻学习：未采纳建议时根据用户人工手打回复自动积累纠偏样本与画像。默认开。"""
    return bool(_read("persona_learning", True))


def moments_vision() -> bool:
    """朋友圈评论看图模式：默认开（仅在用户主动点开评论框时传该条动态裁剪画面给自配模型）；关闭则仅用离线 OCR 文字。"""
    return bool(_read("moments_vision", True))


def connection_mode() -> str:
    """模型连接方式：'api'（API Key 直连）或 'cli'（主流大厂 CLI Agent 免 Key）。"""
    v = str(_read("connection_mode") or "api").strip().lower()
    return v if v in ("api", "cli") else "api"


def cli_agent() -> str:
    """当前选中的 CLI Agent id（如 'codex' / 'claude' / 'gemini' / 'qwen' / 'opencode' / 'kimi'）。"""
    return str(_read("cli_agent") or "").strip().lower()


def cli_model() -> str:
    """CLI Agent 可选自定义模型覆盖，留空使用该 CLI 默认模型。"""
    return str(_read("cli_model") or "").strip()


def use_jev() -> bool:
    """是否启用独立的「判断 · Jev（可选）」情感判断与打分排序（API 与 CLI 模式均可自由开关）。"""
    v = _read("use_jev")
    if v is not None:
        return bool(v)
    return connection_mode() == "api" and has_jev_key()


def default_companion_on() -> bool:
    """新对话默认是否开启伴聊（默认 False = 关闭，按需点击挂耳「伴聊」开启并按会话记住）。"""
    return bool(_read("default_companion_on", False))


def default_sync_on() -> bool:
    """新对话默认是否开启同步落盘（默认 False = 关闭，按需点击挂耳「同步」开启并按会话记住）。"""
    return bool(_read("default_sync_on", False))


def sync_chats() -> list[str]:
    """按需开启了本地同步（JSONL）的会话白名单。"""
    return _chat_names(_read("sync_chats"))


def muted_sync_chats() -> list[str]:
    """在「新对话默认开启同步」模式下手动关闭同步的会话黑名单。"""
    return _chat_names(_read("muted_sync_chats"))


def is_chat_synced(chat_name: str) -> bool:
    title = conversation_name(chat_name)
    if not title:
        return False
    if default_sync_on():
        return title not in muted_sync_chats()
    return title in sync_chats()


def set_chat_synced(chat_name: str, on: bool) -> list[str]:
    """即时开/关某个会话的本地落盘同步，并同步维护白/黑名单写回 config.json。"""
    title = conversation_name(chat_name)
    enabled = sync_chats()
    muted = muted_sync_chats()
    if not title:
        return enabled
    if on:
        if title not in enabled:
            enabled.append(title)
        if title in muted:
            muted.remove(title)
    else:
        if title in enabled:
            enabled.remove(title)
        if title not in muted:
            muted.append(title)
    save(sync_chats_list=enabled, muted_sync_chats_list=muted)
    return enabled


def enabled_reply_chats() -> list[str]:
    """在「新对话默认关闭伴聊」模式下按需开启了伴聊的会话白名单。"""
    return _chat_names(_read("enabled_reply_chats"))


def muted_reply_chats() -> list[str]:
    """在「新对话默认开启伴聊」模式下手动关闭了伴聊的会话黑名单。"""
    return _chat_names(_read("muted_reply_chats"))


def moments_comments() -> bool:
    """旧配置按原来的默认策略和例外名单还原评论开关，下次保存时单独记录。"""
    enabled = _read("moments_comments")
    if enabled is not None:
        return bool(enabled)
    default = default_companion_on()
    exceptions = _read("muted_reply_chats" if default else "enabled_reply_chats", [])
    if isinstance(exceptions, list) and any(str(item).strip() == MOMENTS_TITLE for item in exceptions):
        return not default
    return default


def is_chat_reply_muted(chat_name: str) -> bool:
    title = resolve_title(chat_name)
    if title == MOMENTS_TITLE:
        return not moments_comments()
    if not title:
        return not default_companion_on()
    if default_companion_on():
        return title in muted_reply_chats()
    return title not in enabled_reply_chats()


def set_chat_reply_muted(chat_name: str, muted: bool) -> list[str]:
    """即时开/关某个会话的伴聊状态，并同步维护白/黑名单写回 config.json。"""
    title = resolve_title(chat_name)
    cur_muted = muted_reply_chats()
    if title == MOMENTS_TITLE:
        save(moments_comments_on=not muted)
        return cur_muted
    cur_enabled = enabled_reply_chats()
    if not title:
        return cur_muted
    if muted:
        if title not in cur_muted:
            cur_muted.append(title)
        if title in cur_enabled:
            cur_enabled.remove(title)
    else:
        if title in cur_muted:
            cur_muted.remove(title)
        if title not in cur_enabled:
            cur_enabled.append(title)
    save(muted_reply_chats_list=cur_muted, enabled_reply_chats_list=cur_enabled)
    return cur_muted


def jev_provider() -> str:
    """判断模型走哪家：openrouter（默认）或 typesafe 直连。"""
    v = _read("jev_provider")
    return v if v in JEV_PROVIDERS else _DEFAULT_JEV


def jev_model() -> str:
    """判断模型 id；空 = 用该来源的默认模型。"""
    return str(_read("jev_model") or "") or JEV_PROVIDERS[jev_provider()].default


def draft_provider() -> str:
    """起草走哪家（见 core/providers.DRAFT_PROVIDERS）。老配置里的 openrouter/deepseek 照样认。"""
    v = _read("draft_provider")
    return v if v in DRAFT_PROVIDERS else _DEFAULT_DRAFT


def draft_provider_name() -> str:
    return DRAFT_PROVIDERS[draft_provider()].name


def draft_model() -> str:
    """起草模型 id；空 = 用该来源的默认模型（有的来源没有默认，那就得自己选）。"""
    return str(_read("draft_model") or "") or DRAFT_PROVIDERS[draft_provider()].default


def draft_base_url() -> str:
    """自定义来源的 Base URL；其余来源用表里的，这里返回空。"""
    return str(_read("draft_base_url") or "") if draft_provider() in CUSTOM else ""


def reply_target() -> bool:
    """群聊指定回复对象：开了才在界面上选回复给谁、才把对象喂给模型。默认关。"""
    return bool(_read("reply_target", False))


def thinking() -> bool:
    """起草时是否开思考模式：慢且贵，默认关。只有 DeepSeek / OpenRouter / Anthropic / Gemini 吃它。"""
    return bool(_read("thinking", False))


def check_update() -> bool:
    """启动时要不要去 GitHub 查一次最新版本号：默认开，只出这一次网，设置里能关。"""
    return bool(_read("check_update", True))


def update_repo() -> str:
    """检查更新的 GitHub 仓库（owner/repo），便于二次开发后指向自己的开源仓库。"""
    raw = _read("update_repo")
    if raw is None:
        return _DEFAULT_UPDATE_REPO
    return str(raw).strip()


def debug_view() -> bool:
    """调试视图：另开一个窗口实时画识别框。默认关，开了子进程才往队列里送帧。"""
    return bool(_read("debug_view", False))


def _read_env(env_name: str) -> str:
    """进程环境优先；没有就读注册表并带进进程环境，之后 core/ 里按 os.environ 读就有了。"""
    v = os.environ.get(env_name, "").strip()
    if not v:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                v = str(winreg.QueryValueEx(k, env_name)[0]).strip()
        except Exception:  # 非 Windows / 没这个值
            v = ""
        if v:
            os.environ[env_name] = v
    return v


def _get_key(env_name: str) -> str:
    """两把 key 之一。新名字空着就退回老版本按来源存的变量（下次保存会抄进新名字）。"""
    return _read_env(env_name) or _read_env(LEGACY[env_name])


def _set_key(env_name: str, value: str) -> None:
    """只写进程环境 + HKCU\\Environment，不写任何文件。"""
    os.environ[env_name] = value
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, env_name, 0, winreg.REG_SZ, value)
    except Exception:
        pass  # 非 Windows（本机 Mac 开发）走不到，忽略


def _notify_env() -> None:
    """告诉别的进程环境变量变了。不能用 SendMessageTimeout 对 HWND_BROADCAST：
    它会逐个窗口等回复，超时 5 秒还按窗口数累加，保存按钮在界面线程上就卡死。
    SendNotifyMessage 把消息交出去就返回。"""
    try:
        fn = ctypes.windll.user32.SendNotifyMessageW
        fn.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p)
        fn.restype = ctypes.c_int
        fn(0xFFFF, 0x001A, 0, "Environment")  # HWND_BROADCAST, WM_SETTINGCHANGE
    except Exception:
        pass


def jev_key() -> str:
    """判断那把 key，两家来源共用。"""
    return _get_key(JEV_ENV)


def has_jev_key() -> bool:
    return bool(jev_key())


def llm_key() -> str:
    """起草那把 key，所有语言模型来源共用。"""
    return _get_key(LLM_ENV)


def has_llm_key() -> bool:
    return bool(llm_key())


has_key = has_jev_key  # 旧名字：界面上「配没配好」问的就是判断模型这把 key


def save(relationship_text: str | None = None, context_n: int | None = None, *,
         jev_provider_text: str | None = None, jev_key_text: str | None = None,
         jev_model_text: str | None = None, draft_provider_text: str | None = None,
         llm_key_text: str | None = None, draft_model_text: str | None = None,
         draft_base_url_text: str | None = None, reply_target_on: bool | None = None,
         style_text: str | None = None, thinking_on: bool | None = None,
         check_update_on: bool | None = None, debug_view_on: bool | None = None,
         lang_text: str | None = None, theme_text: str | None = None,
         sync_chats_list: list[str] | None = None,
         muted_sync_chats_list: list[str] | None = None,
         enabled_reply_chats_list: list[str] | None = None,
         muted_reply_chats_list: list[str] | None = None,
         chat_relationships_map: dict[str, str] | None = None,
         default_companion_on_val: bool | None = None,
         default_sync_on_val: bool | None = None,
         update_repo_text: str | None = None,
         collected_dir_text: str | None = None,
         glow_border_on: bool | None = None,
         group_noise_filter_on: bool | None = None,
         protect_pending_reply_on: bool | None = None,
         persona_learning_on: bool | None = None,
         connection_mode_text: str | None = None,
         cli_agent_text: str | None = None,
         cli_model_text: str | None = None,
         use_jev_on: bool | None = None,
         moments_vision_on: bool | None = None,
         moments_comments_on: bool | None = None) -> None:
    """每个参数为空/None = 保留当前值。两把 key 写进程环境 + HKCU\\Environment，不写任何文件。"""
    data = _load_config()
    jev = jev_provider_text if jev_provider_text in JEV_PROVIDERS else jev_provider()
    draft = draft_provider_text if draft_provider_text in DRAFT_PROVIDERS else draft_provider()
    # 没重填就把老变量里的值抄进新名字，迁移一次性做完（_get_key 已经退回读过老的了）
    wrote_key = False
    for env, typed in ((JEV_ENV, jev_key_text), (LLM_ENV, llm_key_text)):
        value = typed or ("" if _read_env(env) else _get_key(env))
        if value:
            _set_key(env, value)
            wrote_key = True
    if wrote_key:
        _notify_env()
    n = context() if context_n is None else max(3, min(30, int(context_n)))
    # 空串 = 清掉，None = 原样留着（读原始字段，别读补过默认值的那个）
    keep = lambda new, name: str(_read(name) or "") if new is None else str(new).strip()
    flag = lambda new, now: now() if new is None else bool(new)

    raw_theme = str(theme_text).strip().lower() if theme_text is not None else ""
    theme_val = theme() if theme_text is None else (raw_theme if raw_theme in ("light", "dark", "auto") else "light")
    mode_val = connection_mode() if connection_mode_text is None else ("cli" if str(connection_mode_text).strip().lower() == "cli" else "api")
    repo_val = update_repo() if update_repo_text is None else str(update_repo_text).strip()
    cdir_val = str(_read("collected_dir") or "").strip() if collected_dir_text is None else str(collected_dir_text).strip()
    synced = sync_chats() if sync_chats_list is None else _chat_names(sync_chats_list)
    muted_sync = muted_sync_chats() if muted_sync_chats_list is None else _chat_names(muted_sync_chats_list)
    enabled_reply = enabled_reply_chats() if enabled_reply_chats_list is None else _chat_names(enabled_reply_chats_list)
    muted = muted_reply_chats() if muted_reply_chats_list is None else _chat_names(muted_reply_chats_list)
    chat_rels = chat_relationships() if chat_relationships_map is None else _relationships(chat_relationships_map)

    data.update({
        # 关系为空 = 只改别的开关（调试视图/同步开关那种单项保存），别把它写没了
        "relationship": relationship_text or relationship(), "context": n,
        "style": keep(style_text, "style"),
        "jev_provider": jev, "jev_model": keep(jev_model_text, "jev_model"),
        "draft_provider": draft, "draft_model": keep(draft_model_text, "draft_model"),
        "draft_base_url": keep(draft_base_url_text, "draft_base_url"),
        "reply_target": flag(reply_target_on, reply_target),
        "thinking": flag(thinking_on, thinking),
        "check_update": flag(check_update_on, check_update),
        "update_repo": repo_val,
        "collected_dir": cdir_val,
        "glow_border": flag(glow_border_on, glow_border),
        "group_noise_filter": flag(group_noise_filter_on, group_noise_filter),
        "protect_pending_reply": flag(protect_pending_reply_on, protect_pending_reply),
        "persona_learning": flag(persona_learning_on, persona_learning),
        "moments_vision": flag(moments_vision_on, moments_vision),
        "moments_comments": flag(moments_comments_on, moments_comments),
        "connection_mode": mode_val,
        "cli_agent": keep(cli_agent_text, "cli_agent"),
        "cli_model": keep(cli_model_text, "cli_model"),
        "use_jev": flag(use_jev_on, use_jev),
        "debug_view": flag(debug_view_on, debug_view),
        "theme": theme_val,
        "default_companion_on": flag(default_companion_on_val, default_companion_on),
        "default_sync_on": flag(default_sync_on_val, default_sync_on),
        "sync_chats": synced,
        "muted_sync_chats": muted_sync,
        "enabled_reply_chats": enabled_reply,
        "muted_reply_chats": muted,
        "chat_relationships": chat_rels,
    })
    lang = _read("lang") if lang_text is None else lang_text.strip().lower()
    if lang is not None:
        data["lang"] = lang
    _write_config(data)
