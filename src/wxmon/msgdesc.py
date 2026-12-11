"""消息内容 → 可读描述。

微信的图片 / 视频 / 语音 / 表情 / 文件消息，content 字段存的是
CDN 定位参数（UUID + 密钥 + 尺寸/时长/大小），**不含文件字节本身**。

实际字节只可能来自两处：

1. `msg/attach/<md5(room_id)>/<YYYY-MM>/Img/<md5>.dat`
   —— 仅当这条消息曾被点开/自动下载过才存在，且是加密的 .dat；
2. 微信 CDN（`cdnthumburl` 等）
   —— 需要登录态 rkey，无法从本地消息里构造。

撤回的消息通常两者都没有，因此本模块的输出目标是
「把 XML 里所有有用的元信息提取成人话」，
而不是伪装成文件本身。
"""

from __future__ import annotations

import re

# 微信 local_type 对照（只列常用的）
MSG_KIND = {
    1: "文本",
    3: "图片",
    4: "卡片",          # 4.x 里 4 也是 appmsg 类（链接/文件/小程序…）
    34: "语音",
    42: "名片",
    43: "视频",
    47: "表情",
    48: "位置",
    49: "文件",
    50: "通话",
}

# 49（appmsg）的 <type> → 具体子类
APPMSG_KIND = {
    "1": "文本",
    "3": "音乐",
    "4": "视频链接",
    "5": "链接",
    "6": "文件",
    "8": "表情包",
    "19": "聊天记录",
    "33": "小程序",
    "36": "小程序",
    "40": "聊天记录",
    "51": "视频号",
    "57": "引用",
    "63": "直播",
    "2000": "转账",
    "2001": "红包",
}

# 群消息内容形如 "wxid_xxx:\n正文"
_RE_SENDER_PREFIX = re.compile(r"^([A-Za-z0-9_@.\-]{4,64}):\n")


def _strip_sender(content: str) -> str:
    m = _RE_SENDER_PREFIX.match(content or "")
    return content[m.end():] if m else (content or "")


def _attr(body: str, name: str) -> str:
    """取 XML 属性值。"""
    m = re.search(rf'{name}\s*=\s*"([^"]*)"', body)
    return m.group(1) if m else ""


def _tag(body: str, name: str) -> str:
    """取 XML 标签内容。"""
    m = re.search(rf"<{name}>(.*?)</{name}>", body, re.S)
    return m.group(1).strip() if m else ""


def _human_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f}MB"
    if n >= 1024:
        return f"{n / 1024:.0f}KB"
    return f"{n}B" if n else ""


def _int(text: str) -> int:
    try:
        return int(text) if text else 0
    except (TypeError, ValueError):
        return 0


def describe_msg_content(mtype: int, content: str) -> str:
    """把微信消息内容转成可读文本（含尺寸 / 时长 / 文件名 / 大小）。"""
    body = _strip_sender(content)

    if mtype == 1:
        return body.strip()

    if mtype == 3:                                  # 图片
        w, h = _int(_attr(body, "cdnthumbwidth")), _int(_attr(body, "cdnthumbheight"))
        size = _human_size(_int(_attr(body, "length")))
        parts = ["[图片]"]
        if w and h:
            parts.append(f"{w}×{h}")
        if size:
            parts.append(size)
        return " ".join(parts)

    if mtype == 34:                                 # 语音（voicelength 是毫秒）
        secs = _int(_attr(body, "voicelength")) / 1000
        return f"[语音] {secs:.1f}″" if secs else "[语音]"

    if mtype == 43:                                 # 视频
        pl = _int(_attr(body, "playlength"))
        w, h = _int(_attr(body, "cdnthumbwidth")), _int(_attr(body, "cdnthumbheight"))
        parts = ["[视频]"]
        if pl:
            parts.append(f"{pl}″")
        if w and h:
            parts.append(f"{w}×{h}")
        return " ".join(parts)

    if mtype == 47:                                 # 表情
        desc = _attr(body, "desc") or _tag(body, "desc")
        return f"[表情] {desc[:40]}" if desc else "[表情]"

    if mtype == 48:                                 # 位置
        label = _attr(body, "label") or _attr(body, "poiname")
        return f"[位置] {label}" if label else "[位置]"

    if mtype == 42:                                 # 名片
        nick = _attr(body, "nickname")
        return f"[名片] {nick}" if nick else "[名片]"

    if mtype in (4, 49):                            # appmsg：文件 / 链接 / 引用 …
        kind = APPMSG_KIND.get(_tag(body, "type"), "文件")
        title = _tag(body, "title")
        if kind == "文件":
            fn = re.search(r"<appattach>.*?<title>(.*?)</title>", body, re.S)
            if fn:
                title = fn.group(1).strip()
        size = _human_size(_int(_tag(body, "totallen")))
        name = title[:80]
        out = f"[{kind}]"
        if name:
            out += f" {name}"
        if size:
            out += f" · {size}"
        return out

    if mtype in (10000, 10002):
        return body.strip()

    return f"[{MSG_KIND.get(mtype, f'消息({mtype})')}]"


def extract_media_hint(mtype: int, content: str) -> dict:
    """提取媒体定位信息，供「尝试从本地缓存取文件」使用。

    返回 md5 / aeskey / 年月等信息；取不到就是空 dict。
    """
    body = _strip_sender(content)
    out: dict = {"mtype": mtype}
    if mtype == 3:
        out["md5"] = _attr(body, "md5")
        out["aeskey"] = _attr(body, "aeskey") or _attr(body, "cdnthumbaeskey")
    elif mtype == 43:
        out["md5"] = _attr(body, "md5") or _attr(body, "rawmd5")
        out["aeskey"] = _attr(body, "aeskey")
    elif mtype == 49:
        out["md5"] = _tag(body, "md5")
        out["filename"] = _tag(body, "title")
    elif mtype == 47:
        out["md5"] = _attr(body, "md5")
    return {k: v for k, v in out.items() if v}
