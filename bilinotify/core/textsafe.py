# -*- coding: utf-8 -*-
"""Markdown 文本安全：外部文本值转义与 @全体 标签防注入。"""
import re

# 只转义会影响 Markdown 结构的控制符；URL 字段由调用方排除。
_MD_SPECIAL_RE = re.compile(r"([\\`*_{}\[\]()#+>!|~])")
_AT_ALL_RE = re.compile(
    r"<\s*q\s*q\s*b\s*o\s*t\s*-\s*a\s*t\s*-\s*e\s*v\s*e\s*r\s*y\s*o\s*n\s*e\s*/?\s*>",
    re.IGNORECASE,
)

# 这些占位符承载 URL，不应做 Markdown 转义（否则链接会失效）。
URL_KEYS = frozenset(("link", "jump_url"))


def escape_markdown(value):
    """把外部文本（UP 名、标题、动态文案等）转成安全的 Markdown 文本。

    '<' 用全角替换，避免外部文本闭合/伪造 QQ 的标签；其余 Markdown
    控制符用反斜杠转义，保持普通显示文本无变化。
    """
    s = "" if value is None else str(value)
    s = s.replace("<", "＜").replace(">", "＞")
    return _MD_SPECIAL_RE.sub(r"\\\1", s)


def strip_at_all(text):
    """移除文本中所有原始的 QQ @全体 标签（含大小写/空白变体）。"""
    return _AT_ALL_RE.sub("", "" if text is None else str(text))


def safe_format(template, values):
    """用转义后的 values 填充模板；URL 字段保持原样。"""
    safe = {k: (v if k in URL_KEYS else escape_markdown(v)) for k, v in values.items()}
    for key, value in safe.items():
        if not value:
            template = template.replace("**{" + key + "}**", "")
    return template.format(**safe)


# 单独一行的等号或短横线会让 Markdown 把上一段渲染成大标题。
_DIVIDER = re.compile(r"(?m)^[ \t]*(?:=+|-+)[ \t]*\r?$")
_HEADING = re.compile(r"(?m)^([ \t]{0,3})(#{1,6})(?=[ \t])")
_BOLD = re.compile(r"(?<!\\)\*\*(?!\*)(.+?)(?<!\\)\*\*", re.S)
_ESCAPED = re.compile(r"\\" + _MD_SPECIAL_RE.pattern)


def normal_size(text):
    text = _DIVIDER.sub("─────", text)
    return _HEADING.sub(lambda m: m[1] + "\\" + m[2], text)


def has_bold(text):
    return bool(_BOLD.search(text))


def plain_caption(text):
    """纯文本接口不解析 Markdown，去掉加粗标记并还原外部字段转义。"""
    return _ESCAPED.sub(r"\1", _BOLD.sub(r"\1", text))


def limit_caption(text, limit):
    if len(text) <= limit:
        return text
    for match in _BOLD.finditer(text):
        if match.start() < limit < match.end():
            if limit - match.start() <= 4:
                return text[:match.start()]
            return text[:limit - 2] + "**"
    return text[:limit]
