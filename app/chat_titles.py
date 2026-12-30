"""微信标题里的群人数和紧随其后的搜索图标不属于会话名。"""
import re


_SEARCH_ICONS = "QＱqｑα"
_MEMBERS = re.compile(r"\s*[(（]\s*\d{1,4}\s*[)）]\s*[" + _SEARCH_ICONS + r"]?$")


def clean_ocr_title(text: str) -> str:
    """只去一层人数后缀，保留名称本身的数字、括号和字母 Q。"""
    return _MEMBERS.sub("", text.strip())


def saved_title(value: str | None) -> str:
    """旧版已去掉普通人数后缀，只漏掉末尾带搜索图标的情况。"""
    name = str(value or "").strip()
    if name == "当前会话":  # 旧版识别失败时生成的占位名
        return ""
    return clean_ocr_title(name) if name.endswith(tuple(_SEARCH_ICONS)) else name
