"""微信群系统消息解析（10000 / 10002 类型）。

微信各版本系统消息文案有差异，所以这里不写死整句正则，而是用
「关键字锚点 + 引号片段语义选择」，覆盖：

    "张三"退出了群聊
    “李四”退出了群聊
    "王五" 退出了群聊                 （中间是 U+2005）
    你退出了群聊
    你将"赵六"移出了群聊
    "群主"将"钱七"移出了群聊
    你被"孙八"移出了群聊
    "周九"邀请"吴十"加入了群聊
    "郑十一"通过扫描"你"分享的二维码加入群聊
    "张三"通过群聊邀请确认加入群聊
"""
from __future__ import annotations

import re
from typing import Optional

from .models import SystemEvent, LEAVE, KICK, SELF_LEAVE, JOIN, UNKNOWN

# 引号对：中文双引号、直双引号、直角引号、中文单引号、直单引号
QUOTE_PAIRS = (("“", "”"), ('"', '"'), ("「", "」"), ("‘", "’"), ("'", "'"))

# 需要清洗的不可见 / 特殊空白
_JUNK = dict.fromkeys(
    map(ord, "\u2005\u200b\u200c\u200d\ufeff\u2028\u2029\xa0\t\r\n"), " "
)
_WS = re.compile(r"[ \u3000]+")
_RE_CALL_YOU = re.compile(r"^你将\s*")
_RE_AT_YOU = re.compile(r"^你被\s*")


def normalize(text: str) -> str:
    """归一化：去零宽字符、统一空白、压缩连续空格。"""
    if not text:
        return ""
    return _WS.sub(" ", text.translate(_JUNK)).strip()


# ---------------- 微信 4.x 模板消息（sysmsgtemplate） ----------------
#
# 4.x 的成员变动不再给纯文本，而是：
#   <sysmsg type="sysmsgtemplate"><sysmsgtemplate>
#     <content_template>
#       <template><![CDATA["$username$"邀请"$names$"加入了群聊]]></template>
#       <link_list>
#         <link name="username"><memberlist><member>
#             <username>wxid_xxx</username><nickname>张三</nickname>
#         </member></memberlist></link>
#         <link name="names" ...>...</link>
#       </link_list>
#     </content_template>
#   </sysmsgtemplate></sysmsg>
#
# 占位符 $xxx$ 要按 link name 替换成昵称，才能交给下游的纯文本解析。
_RE_TEMPLATE = re.compile(
    r"<template><!\[CDATA\[(.*?)\]\]></template>", re.S)
_RE_LINK_BLOCK = re.compile(
    r'<link\s+name="([^"]+)"[^>]*>(.*?)</link>', re.S)
_RE_MEMBER_NICK = re.compile(
    r"<member>.*?<nickname><!\[CDATA\[(.*?)\]\]></nickname>.*?</member>", re.S)
_RE_MEMBER_ALL = re.compile(r"<member>(.*?)</member>", re.S)
_RE_SEPARATOR = re.compile(r"<separator><!\[CDATA\[(.*?)\]\]></separator>", re.S)
_RE_PLACEHOLDER = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$")


def expand_sysmsgtemplate(content: str) -> str:
    """把 4.x 的 sysmsgtemplate 渲染成纯文本；非模板消息原样返回。

    拿不到模板或缺 link 数据时返回原文，让下游按「解析失败」处理，
    而不是拼出一个含 $names$ 的错误事件。
    """
    if not content or "sysmsgtemplate" not in content:
        return content

    tmpl_m = _RE_TEMPLATE.search(content)
    if not tmpl_m:
        return content
    template = tmpl_m.group(1)
    if not _RE_PLACEHOLDER.search(template):
        return template        # 已是纯文案

    # 收集 link name → 显示名
    values: dict[str, str] = {}
    for name, block in _RE_LINK_BLOCK.findall(content):
        if name in values:
            continue
        nick = _RE_MEMBER_NICK.search(block)
        if nick:
            values[name] = nick.group(1)
            continue
        # 多成员：按 <separator> 连接
        members = _RE_MEMBER_ALL.findall(block)
        if not members:
            continue
        sep_m = _RE_SEPARATOR.search(block)
        sep = sep_m.group(1) if sep_m else "、"
        names = []
        for mem in members:
            n = re.search(r"<nickname><!\[CDATA\[(.*?)\]\]></nickname>", mem, re.S)
            if n:
                names.append(n.group(1))
        if names:
            values[name] = sep.join(names)

    def repl(m: re.Match) -> str:
        key = m.group(0)[1:-1]              # 去掉两侧 $
        return values.get(key, m.group(0))

    rendered = _RE_PLACEHOLDER.sub(repl, template)
    # 仍有未替换的占位符 → 数据不全，返回原文避免产生错名字
    return rendered if not _RE_PLACEHOLDER.search(rendered) else content


def _quoted_spans(text: str) -> list[tuple[int, int, str]]:
    """返回 text 中所有「成对引号内容」的 (start, end, content)。"""
    spans: list[tuple[int, int, str]] = []
    i, n = 0, len(text)
    while i < n:
        matched = False
        for open_q, close_q in QUOTE_PAIRS:
            if text[i] != open_q:
                continue
            j = text.find(close_q, i + 1)
            if j > i:
                spans.append((i, j, text[i + 1 : j].strip()))
                i = j + 1
                matched = True
                break
        if not matched:
            i += 1
    return [s for s in spans if s[2]]


def _split_before(text: str, keyword: str) -> tuple[str, list[tuple[int, int, str]]]:
    """以 keyword 为界切开，返回 (左侧文本, 左侧的引号片段)。"""
    idx = text.rfind(keyword)
    left = text[:idx] if idx >= 0 else ""
    left = left.rstrip()
    return left, _quoted_spans(left)


def _bare_name(left: str) -> Optional[str]:
    name = left.strip(" :：,，.。!！")
    if 0 < len(name) <= 40 and not any(k in name for k in ("群聊", "邀请", "扫描", "分享")):
        return name
    return None


def parse_system_message(content: str) -> Optional[SystemEvent]:
    """解析一条系统消息，返回 SystemEvent；不是成员变动则返回 None。"""
    # 微信 4.x：先把 sysmsgtemplate 渲染成纯文本，再走下面的统一解析。
    # 否则会解析出 "$names$" 这种占位符字面量当成员名。
    content = expand_sysmsgtemplate(content)
    text = normalize(content)
    if not text:
        return None

    # ---------------- 被移出群聊 ----------------
    if "移出了群聊" in text:
        left, spans = _split_before(text, "移出了群聊")

        if left.startswith("你被"):
            # 你被"孙八"移出了群聊 —— 被踢的是「你」
            op = spans[0][2] if spans else _bare_name(left[2:])
            return SystemEvent(action=KICK, name="你", operator=op, raw=text)

        if left.startswith("你将") and spans:
            # 你将"赵六"移出了群聊
            return SystemEvent(action=KICK, name=spans[-1][2], operator="你", raw=text)

        if len(spans) >= 2:
            # "群主"将"钱七"移出了群聊
            return SystemEvent(action=KICK, name=spans[-1][2], operator=spans[-2][2], raw=text)
        if len(spans) == 1:
            # 混合写法：群主将"李四"移出了群聊（操作者没有引号）
            before = left[: spans[0][0]].strip()
            if before.endswith("将"):
                before = before[:-1].strip()
            operator = None
            if before:
                operator = "你" if _RE_CALL_YOU.match(before) else _bare_name(before)
            return SystemEvent(action=KICK, name=spans[0][2], operator=operator, raw=text)

        # 无引号版本：你将张三移出了群聊 / 群主将钱七移出了群聊
        bare = left.strip()
        if bare.startswith("你将"):
            name = _bare_name(bare[2:])
            if name:
                return SystemEvent(action=KICK, name=name, operator="你", raw=text)
        idx = bare.rfind("将")
        if idx > 0:
            name = _bare_name(bare[idx + 1 :])
            if name:
                return SystemEvent(action=KICK, name=name, operator=_bare_name(bare[:idx]), raw=text)
        name = _bare_name(bare)
        if name:
            return SystemEvent(action=KICK, name=name, raw=text)
        return None

    # ---------------- 退出群聊 ----------------
    if "退出了群聊" in text:
        left, spans = _split_before(text, "退出了群聊")
        if spans:
            return SystemEvent(action=LEAVE, name=spans[-1][2], raw=text)
        name = _bare_name(left)
        if name:
            action = SELF_LEAVE if name == "你" else LEAVE
            return SystemEvent(action=action, name=name, raw=text)
        return None

    # ---------------- 加入群聊 ----------------
    if "加入了群聊" in text or "加入群聊" in text:
        keyword = "加入了群聊" if "加入了群聊" in text else "加入群聊"
        left, spans = _split_before(text, keyword)

        if not spans:
            # 无引号版本：周九邀请吴十加入了群聊 / 郑十一通过扫描…加入群聊
            bare = left.strip()
            if "邀请" in bare:
                idx = bare.rfind("邀请")
                name = _bare_name(bare[idx + 2 :])
                if name:
                    return SystemEvent(action=JOIN, name=name,
                                       operator=_bare_name(bare[:idx]), raw=text)
            if "通过" in bare:
                name = _bare_name(bare.split("通过")[0])
                if name:
                    return SystemEvent(action=JOIN, name=name, raw=text)
            name = _bare_name(bare)
            if name:
                return SystemEvent(action=JOIN, name=name, raw=text)
            return None

        if "邀请" in left:
            # "周九"邀请"吴十"加入了群聊 —— 入群的是最后一个
            name = spans[-1][2]
            operator = spans[-2][2] if len(spans) >= 2 else None
            return SystemEvent(action=JOIN, name=name, operator=operator, raw=text)

        if "通过" in left:
            # "郑十一"通过扫描"你"分享的二维码加入群聊 —— 入群的是第一个
            return SystemEvent(action=JOIN, name=spans[0][2], raw=text)

        return SystemEvent(action=JOIN, name=spans[-1][2], raw=text)

    # ---------------- 其它群系统消息 ----------------
    if any(
        k in text
        for k in (
            "修改群名为",
            "修改了群名",
            "拍了拍",
            "撤回了一条消息",
            "群聊邀请确认",
            "成为了新群主",
        )
    ):
        return SystemEvent(action=UNKNOWN, name="", raw=text)

    return None


def looks_like_member_change(content: str) -> bool:
    """预过滤：这条系统消息是否和成员进出有关。

    4.x 的 sysmsgtemplate 原文里关键词在 <template> 内，
    先渲染一遍再判断，避免模板结构变化时漏过。
    """
    t = normalize(expand_sysmsgtemplate(content))
    if any(k in t for k in ("退出了群聊", "移出了群聊", "加入了群聊")):
        return True
    # 兜底：模板没渲染成功，但确实是成员变动的模板
    raw = normalize(content)
    return ("sysmsgtemplate" in raw
            and any(k in raw for k in ("加入", "退出", "移出")))


def match_display_name(display: str, candidates: dict[str, str]) -> Optional[str]:
    """把系统消息里的显示名映射回 wxid。

    candidates: wxid -> 显示名
    先精确匹配，再忽略空白/大小写的宽松匹配。
    """
    if not display:
        return None
    if display in candidates:
        return display  # 调用方可能直接传了 wxid
    for wxid, name in candidates.items():
        if name == display:
            return wxid
    key = _norm_name(display)
    for wxid, name in candidates.items():
        if _norm_name(name) == key:
            return wxid
    return None


def _norm_name(name: str) -> str:
    return _WS.sub("", name or "").strip().lower()
