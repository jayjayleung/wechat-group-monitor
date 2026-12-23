"""微信 4.x 客户端：内存扫描 key + SQLCipher 只读查询本地数据库。

与 wcferry 版（3.9.x）实现同一套接口，由 wxclient_factory 选择：
  connect / is_login / list_rooms / resolve_room_name / match_rooms / get_members
  start_msg_stream / get_msg / running / stop_msg_stream

两路检测（与 3.9.x 版架构一致）：
  ① 系统消息轮询：message_N.db 各群 Msg_<md5> 表里的 type=10000 消息
  ② 全量成员 diff：contact.db 的 chatroom_member 表（Monitor 轮询兜底）

全程只读：不注入微信进程、不修改任何文件。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# 群消息内容形如 "wxid_xxx:\n正文"，这个前缀才是权威的发送者标识。
# real_sender_id 是各 message_N.db 的内部索引，不能当 name2id.rowid 用
# （实测该群 25/25 条前缀能对上成员表，而 real_sender_id 映射 0/25 命中）。
_RE_SENDER_PREFIX = re.compile(r"^([A-Za-z0-9_@.\-]{4,64}):\n")

log = logging.getLogger("wxmon.v4")

try:
    import sqlcipher3
    HAS_SQLCIPHER = True
except Exception:  # pragma: no cover
    sqlcipher3 = None
    HAS_SQLCIPHER = False

from ._v4 import hunt, list_weixin_processes, find_main_weixin_pid

_CANDIDATE_ROOTS = [
    r"D:\xwechat_files",
    r"E:\xwechat_files",
    r"C:\xwechat_files",
]

_REG_KEY = r"Software\Tencent\Weixin"
_ZSTD_MAGIC = bytes.fromhex("28b52ffd")


@dataclass
class V4Msg:
    """仿 wcferry.WxMsg 的最小结构，供 Monitor._on_message 消费。"""

    type: int
    content: str
    roomid: str
    sender: str = ""
    ts: int = 0
    msg_id: str = ""        # server_id，撤回原文缓冲的主键用
    sender_name: str = ""
    # 撤回通知直接携带的原文。
    # 回溯补报时（程序未运行期间发生的撤回），msgs 缓冲是空的，
    # 靠 Monitor 反查必然失败；这里把原文一起带上，避免丢内容。
    recall_original: str = ""


def _decode_msg_content(content, ct: int) -> str:
    """4.x 消息内容：WCDB_CT_message_content=4 表示 zstd 压缩。"""
    if isinstance(content, str):
        return content
    if not content:
        return ""
    if ct == 4 or content[:4] == _ZSTD_MAGIC:
        try:
            import zstandard

            return zstandard.ZstdDecompressor().decompress(
                content, max_output_size=4 << 20).decode("utf-8", "replace")
        except Exception:
            return ""
    return content.decode("utf-8", "replace")


def _registry_data_root() -> Optional[Path]:
    """从注册表读 4.x 数据目录（FileSavePath / OldFileSavePath）。"""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_KEY) as key:
            for name in ("FileSavePath", "OldFileSavePath", "SavePath"):
                try:
                    value, _ = winreg.QueryValueEx(key, name)
                except OSError:
                    continue
                if not value:
                    continue
                text = str(value)
                if "wechat_files" in text:
                    text = text.replace("wechat_files", "xwechat_files")
                path = Path(text)
                if path.exists():
                    return path
    except Exception:
        pass
    return None


def find_db_root() -> Optional[Path]:
    r"""定位 xwechat_files\<wxid>\db_storage。"""
    roots: list[Path] = []
    reg = _registry_data_root()
    if reg:
        roots.append(reg)
    roots.extend(Path(p) for p in _CANDIDATE_ROOTS)
    roots.append(Path.home() / "Documents" / "xwechat_files")

    for root in roots:
        if not root.exists():
            continue
        if (root / "db_storage").is_dir() and root.name.lower() != "xwechat_files":
            return root / "db_storage"
        try:
            children = sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            continue
        for child in children:
            storage = child / "db_storage"
            if storage.is_dir():
                return storage
    return None


def _wx_version_from_pe(exe_path: str) -> str:
    """从微信 4.x 的 Weixin.exe PE 资源段读点分版本号（4.2.0.53）。"""
    import ctypes
    import ctypes.wintypes as wt
    import os

    try:
        if not exe_path or not os.path.exists(exe_path):
            return ""
        version = ctypes.WinDLL("version")
        version.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(wt.DWORD)]
        version.GetFileVersionInfoSizeW.restype = wt.DWORD
        version.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
        version.GetFileVersionInfoW.restype = wt.BOOL
        version.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                           ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.UINT)]
        version.VerQueryValueW.restype = wt.BOOL

        handle = wt.DWORD()
        size = version.GetFileVersionInfoSizeW(exe_path, ctypes.byref(handle))
        if not size:
            return ""
        data = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(exe_path, 0, size, ctypes.byref(data)):
            return ""

        # 1) 读 Translation 表，尽量取本机语言；失败时用 0804（简中）
        pairs: list[tuple[int, int]] = []
        val = ctypes.c_void_p()
        ln = wt.UINT()
        if version.VerQueryValueW(data, "\\VarFileInfo\\Translation",
                                  ctypes.byref(val), ctypes.byref(ln)):
            raw = ctypes.string_at(val.value, ln.value * 4)
            for i in range(0, len(raw), 4):
                lang = int.from_bytes(raw[i:i + 2], "little")
                cp = int.from_bytes(raw[i + 2:i + 4], "little")
                if lang or cp:
                    pairs.append((lang, cp))
        pairs = pairs or [(0x0804, 0x04B0)]

        for lang, cp in pairs:
            for name in ("FileVersion", "ProductVersion"):
                key = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\{name}"
                if version.VerQueryValueW(data, key, ctypes.byref(val), ctypes.byref(ln)):
                    text = ctypes.wstring_at(val.value, max(0, ln.value - 1)).strip("\x00")
                    if text:
                        return text
    except Exception:
        pass
    return ""


def _wxid_from_dir(raw: str) -> str:
    """账号目录名 wxid_xxx_abcd → 真实 wxid（去掉 4 位 hex 后缀）。"""
    import re
    m = re.match(r"^(wxid_[0-9a-zA-Z]+?)(?:_[0-9a-f]{4})?$", raw or "")
    return m.group(1) if m else (raw or "")


_PROFILE_CACHE: dict = {"at": 0.0, "data": None}
_PROFILE_TTL = 60.0          # 微信版本/进程信息不需要秒级刷新
_PROFILE_OFFLINE_TTL = 3.0   # 离线态缓存更短：登录后要尽快反映出来


def _db_storage_fresh(db_root: Optional[Path], max_age: float = 1800.0) -> bool:
    """db_storage 里最近 max_age 秒内是否有文件被写过（微信在线时 WAL 频繁更新）。"""
    if not db_root:
        return False
    latest = 0.0
    try:
        root = Path(db_root)
        patterns = (
            "contact/contact.db", "contact/contact.db-wal",
            "message/message_*.db", "message/message_*.db-wal",
            "session/session.db", "session/session.db-wal",
            "message/message_fts.db", "message/message_fts.db-wal",
        )
        for pat in patterns:
            for p in root.glob(pat):
                try:
                    mt = p.stat().st_mtime
                    if mt > latest:
                        latest = mt
                except OSError:
                    continue
    except Exception:
        return False
    return latest > 0 and (time.time() - latest) <= max_age


def wx_profile(force: bool = False) -> dict:
    """当前微信 4.x 的身份信息：wxid、昵称、版本号、进程信息。

    注意：读 PE 版本头 + 枚举进程约 130ms，而 /api/status 会频繁调用，
    在 QtWebEngine 里这是主线程，必须缓存，否则界面周期性卡顿。

    离线时必须把 wxid / 版本清空：这些值来自「账号目录名」和「PE 文件」，
    微信退出后依然能读到，于是界面会一直显示着账号，像是还连着。
    只有 pid 是 0 表示没进程 —— 用户根本不会注意到这个差别。
    """
    now = time.time()
    procs = list_weixin_processes()
    online = bool(procs)
    if not online:
        # 进程枚举不可靠时（高完整性微信 vs 中等完整性监控程序），
        # 只要数据库仍在写入就视为在线。
        online = _db_storage_fresh(find_db_root())

    cached = _PROFILE_CACHE["data"]
    if not force and cached is not None:
        ttl = _PROFILE_TTL if online else _PROFILE_OFFLINE_TTL
        # 在线态变了立刻失效，别让「刚退出」还显示已连接
        if (now - _PROFILE_CACHE["at"] < ttl
                and bool(cached.get("online")) == online):
            return dict(cached)

    if not online:
        data = {
            "wxid": "",
            "nickname": "",
            "version": "",
            "pid": 0,
            "mode": "v4",
            "online": False,
        }
        _PROFILE_CACHE["data"] = data
        _PROFILE_CACHE["at"] = now
        return dict(data)

    main = find_main_weixin_pid() if procs else None
    exe = main.path if main else ""
    db_root = find_db_root()
    wxid = _wxid_from_dir(db_root.parent.name) if db_root else ""
    version = _wx_version_from_pe(exe) if exe else ""
    data = {
        "wxid": wxid,
        "nickname": "",
        "version": version or "4.x",
        "pid": main.pid if main else 0,
        "mode": "v4",
        "online": True,
    }
    _PROFILE_CACHE["data"] = data
    _PROFILE_CACHE["at"] = now
    return dict(data)


def _decode_sex(buf) -> int:
    """从 contact.extra_buffer（protobuf）取性别。

    实测结构：field 1=?, 2=**性别**(0未知/1男/2女), 5=国家码(CN/IS/...),
    6=省份(Guangdong...)。94% 的联系人是 0（纯陌生人微信不存性别）。
    """
    if not buf:
        return 0
    b = bytes(buf) if not isinstance(buf, (bytes, bytearray)) else buf
    if not b:
        return 0
    i = 0
    n = len(b)
    while i < n:
        # 读 tag
        shift = val = 0
        while i < n:
            byte = b[i]; i += 1
            val |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
            if shift > 63:
                return 0
        field, wt = val >> 3, val & 0x07
        if wt == 0:
            shift = v = 0
            while i < n:
                byte = b[i]; i += 1
                v |= (byte & 0x7F) << shift
                if not byte & 0x80:
                    break
                shift += 7
                if shift > 63:
                    return 0
            if field == 2:
                return v if v in (0, 1, 2) else 0
        elif wt == 2:
            shift = ln = 0
            while i < n:
                byte = b[i]; i += 1
                ln |= (byte & 0x7F) << shift
                if not byte & 0x80:
                    break
                shift += 7
                if shift > 63:
                    return 0
            i += ln
        elif wt == 5:
            i += 4
        elif wt == 1:
            i += 8
        else:
            return 0
    return 0


_MEMBER_CHANGE_KW = (
    "加入了群聊", "加入群聊", "移出了群聊", "移出群聊",
    "退出了群聊", "退出群聊", "被移出", "移出了本群",
)


def _looks_like_member_change(text: str) -> bool:
    """轻量判断系统消息是否与成员变动有关（回溯用，避免导入 parser 循环依赖）。"""
    return any(k in text for k in _MEMBER_CHANGE_KW)


def _pb_varint(buf: bytes, i: int) -> tuple[int, int]:
    """读一个 protobuf varint，返回 (值, 新偏移)。"""
    v = 0
    shift = 0
    n = len(buf)
    while i < n:
        b = buf[i]
        i += 1
        v |= (b & 0x7F) << shift
        if not (b & 0x80):
            return v, i
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")
    raise ValueError("truncated varint")


def _pb_fields(buf: bytes) -> list[tuple[int, int, object]]:
    """极简 protobuf 字段解析（够解析 chat_room.ext_buffer 即可）。"""
    i = 0
    n = len(buf)
    out: list[tuple[int, int, object]] = []
    while i < n:
        tag, i = _pb_varint(buf, i)
        field, wire = tag >> 3, tag & 7
        if wire == 0:
            val, i = _pb_varint(buf, i)
            out.append((field, wire, val))
        elif wire == 2:
            ln, i = _pb_varint(buf, i)
            out.append((field, wire, buf[i:i + ln]))
            i += ln
        elif wire == 1:
            out.append((field, wire, buf[i:i + 8]))
            i += 8
        elif wire == 5:
            out.append((field, wire, buf[i:i + 4]))
            i += 4
        else:
            break
    return out


def _parse_chatroom_members(raw: bytes) -> list[dict]:
    """解析 chat_room.ext_buffer：返回 [{wxid, name, flags, inviter}]。

    结构：顶层 repeated field 1 (length-delimited) = 每个成员；
    成员内 field1=wxid, field2=群昵称, field3=flags, field4=邀请人。
    解析失败返回空列表，调用方自行降级。
    """
    members: list[dict] = []
    if not raw:
        return members
    try:
        top = _pb_fields(raw)
    except Exception:
        return members
    for f, w, v in top:
        if f != 1 or w != 2 or not isinstance(v, (bytes, bytearray)):
            continue
        d: dict = {}
        try:
            for fi, wi, vi in _pb_fields(bytes(v)):
                if fi == 1 and wi == 2:
                    d["wxid"] = bytes(vi).decode("utf-8", "replace")
                elif fi == 2 and wi == 2:
                    d["name"] = bytes(vi).decode("utf-8", "replace")
                elif fi == 3 and wi == 0:
                    d["flags"] = int(vi)
                elif fi == 4 and wi == 2:
                    d["inviter"] = bytes(vi).decode("utf-8", "replace")
        except Exception:
            continue
        if d.get("wxid"):
            members.append(d)
    return members


class WxClientV4:
    """4.x：只读扫 key，之后所有数据从本地 SQLCipher 库读取。"""

    # WAL 无变化时的兜底全扫间隔。
    # 注意：全扫要对每个群的表各发一条 SQL（走 SQLCipher 解密），
    # 220 群时 5 秒一次 = 46 次/秒，会把 CPU 吃满；30 秒足够兜底
    # （正常事件由 WAL 变化即时触发，不依赖这个间隔）。
    _msg_fallback_interval = 30.0
    # WAL 检测轮询间隔：只 stat 唯一 db 文件（通常 8 个），0.5s 足够
    _msg_watch_interval = 0.5

    def __init__(self, cfg=None):
        if not HAS_SQLCIPHER:
            raise RuntimeError(
                "未安装 sqlcipher3。请执行: pip install sqlcipher3-wheels")
        self.cfg = cfg
        self.db_dir: Optional[Path] = None
        self.contact_db: Optional[Path] = None
        self.keys: dict[str, str] = {}
        self._rooms_cache: dict[str, str] = {}
        self.self_wxid: str = ""
        # 消息轮询
        self._msg_rooms: list[str] = []
        self._msg_targets: list[tuple[str, str, Path]] = []
        self._msg_queue: Optional[queue.Queue] = None
        self._msg_stop: Optional[threading.Event] = None
        self._msg_thread: Optional[threading.Thread] = None
        cache_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "wxmon"
        cache_dir.mkdir(parents=True, exist_ok=True)
        self._key_cache_path = cache_dir / "w4keys.json"
        # contact.db 常驻连接：避免每条 SQL 都 open+PRAGMA key+close
        # （220 个群逐个查时曾把 UI 卡死几十秒）
        self._contact_conn = None
        self._contact_lock = threading.Lock()

    # ---------------- 身份（供 UI 显示） ----------------
    def _self_identity(self) -> tuple[str, str]:
        """从账号目录 + contact.db 解析 (wxid, 昵称)。"""
        wxid = nickname = ""
        if not self.db_dir:
            return "", ""
        wxid = _wxid_from_dir(self.db_dir.parent.name)
        for sql, params in (
            ("SELECT username, nick_name FROM contact WHERE username = ? LIMIT 1", (wxid,)),
            ("SELECT username, nick_name FROM contact WHERE username LIKE ? LIMIT 1",
             (wxid[:14] + "%",)),
        ):
            try:
                rows = self._query(sql, params)
            except Exception:
                rows = []
            if rows:
                wxid = rows[0][0] or wxid
                nickname = rows[0][1] or ""
                break
        return wxid, nickname

    def _my_wxid(self) -> str:
        """当前登录账号的 wxid（懒加载并缓存）。"""
        if self.self_wxid:
            return self.self_wxid
        try:
            wxid, _nick = self._self_identity()
            if wxid:
                self.self_wxid = wxid
        except Exception:
            pass
        return self.self_wxid

    def _sender_wxid(self, row_id, id_map: dict | None = None) -> tuple[str, bool]:
        """real_sender_id → (wxid, 是否自己)。

        微信给「当前登录用户」用的内部代号是 `tmessage`（name2id 里
        rowid=2 那一行），而且自己发的消息内容**不带** "wxid_xxx:" 前缀。
        这两点决定了：只靠内容前缀去认发送者，自己发的消息会认不出来，
        最终退化成「某成员」。
        """
        if not row_id:
            return "", False
        try:
            uid = int(row_id)
        except (TypeError, ValueError):
            return "", False

        name = (id_map or {}).get(uid, "")
        if not name:
            try:
                r = self._query("SELECT username FROM name2id WHERE rowid=?", (uid,))
                name = (r[0][0] if r else "") or ""
            except Exception:
                name = ""

        me = self._my_wxid()
        if name == "tmessage" or (me and name == me):
            return me or "tmessage", True
        return name, False

    def wx_profile(self, force: bool = False) -> dict:
        """4.x 模式身份：wxid + 昵称 + 客户端版本号。

        离线时必须原样返回空身份：_self_identity() 是从「账号目录名」
        反推 wxid 的，微信退出后目录还在，补回去就会让界面继续显示
        账号信息，用户看不出已经断开了。
        """
        base = wx_profile(force=force) if force else wx_profile()
        if not base.get("online"):
            return base
        try:
            wxid, nickname = self._self_identity()
            if wxid:
                base["wxid"] = wxid
            base["nickname"] = nickname
        except Exception:
            pass
        return base

    # ---------------- 群主（补报事件的操作人参考） ----------------
    def room_owner(self, room_id: str) -> dict:
        """群主 wxid + 昵称。

        补报/轮询事件是「成员列表比对」发现的，微信 4.x 根本不存别人的
        退群/踢人系统消息（实测：全库 sysmsgtemplate 只有「加入群聊」和
        「你被 X 移出」两种），所以这类事件的「操作人」无从得知。
        唯一能提供的事实是「本群群主是谁」：踢人只可能由群主或管理员发起，
        把它作为候选展示，比编一个操作人诚实。
        """
        rid = (room_id or "").strip()
        if not rid:
            return {"wxid": "", "name": ""}
        cache = getattr(self, "_owner_cache", None)
        if cache is None:
            cache = self._owner_cache = {}
        if rid in cache:
            return dict(cache[rid])

        owner_wxid = ""
        try:
            rows = self._query(
                "SELECT owner FROM chat_room WHERE username = ? LIMIT 1", (rid,))
            if rows:
                owner_wxid = rows[0][0] or ""
        except Exception:
            owner_wxid = ""

        name = ""
        if owner_wxid:
            try:
                rows = self._query(
                    "SELECT nick_name FROM contact WHERE username = ? LIMIT 1",
                    (owner_wxid,))
                if rows:
                    name = rows[0][0] or ""
            except Exception:
                name = ""

        out = {"wxid": owner_wxid, "name": name or owner_wxid}
        cache[rid] = out
        return dict(out)

    # ---------------- 连接 ----------------
    def _under_db_root(self, root: Path) -> Optional[Path]:
        direct = root / "db_storage"
        if direct.is_dir():
            return direct
        try:
            for child in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if (child / "db_storage").is_dir():
                    return child / "db_storage"
        except OSError:
            pass
        return None

    def connect(self, retries: int = 1) -> None:
        configured = getattr(self.cfg, "db_root", None) if self.cfg else None
        if configured:
            root = Path(configured)
            self.db_dir = self._under_db_root(root) if root.name.lower() != "db_storage" else root
            if self.db_dir is None:
                raise RuntimeError(f"配置的 client.db_root 下没有 db_storage: {root}")
        else:
            self.db_dir = find_db_root()
        if not self.db_dir:
            raise RuntimeError(
                "找不到微信 4.x 数据目录（xwechat_files/*/db_storage）。"
                "请在 config.yaml 里用 wcf.db_root 指定。")
        log.info("4.x 数据目录: %s", self.db_dir)

        self.keys = self._hunt_keys()
        rel = next((r for r in self.keys if r.endswith("contact/contact.db")), None)
        if rel is None:
            raise RuntimeError("未找到 contact.db 的 key")
        self.contact_db = self.db_dir / rel.replace("/", os.sep)
        n = self._query("SELECT count(*) FROM chat_room", one=True)
        log.info("contact.db 已打开，群 %s 个", n)

    def is_login(self) -> bool:
        """是否真的登录中（进程在线 + 数据库新鲜）。

        历史 bug：早期只判断「能读到 contact.db」，但微信退出后
        数据库文件还在、SQLCipher 连接也还开着，于是永远显示已连接。

        注意：微信自动更新后可能以高完整性（管理员）身份运行，而监控程序
        是中等完整性，进程枚举（快照/tasklist/WMI 之外的途径）可能看不到它。
        所以进程枚举为空时不能直接判离线 —— 还要看数据库是否仍在写入。
        """
        # 1) 进程检查
        procs: list = []
        try:
            procs = list_weixin_processes()
        except Exception as e:
            log.debug("is_login: 进程探测异常(%r)，用数据库活跃度兜底", e)

        # 2) 数据库活跃度：不只看 contact.db（可能几十分钟不写），
        #    取 db_storage 里最近被写过的 db / wal；在线聊天时 message WAL 每秒都变。
        age = self._db_activity_age()

        if not procs:
            if age is None or age > 30 * 60:
                log.debug("is_login: 进程枚举为空且数据库 %.0f 秒未更新 -> 判离线",
                          age if age is not None else -1)
                return False
            log.debug("is_login: 进程枚举为空，但数据库 %.0f 秒前仍在写入 -> 判在线", age)
        elif age is not None and age > 30 * 60:
            log.debug("is_login: 数据库已 %.0f 秒未更新(进程仍在) -> 判离线", age)
            return False

        # 3) 可读性（连接是否真的通）
        if self.contact_db is None:
            log.debug("is_login: contact_db 未打开 -> 判离线")
            return False
        try:
            n = self._query("SELECT count(*) FROM chat_room", one=True)
            if n is not None:
                return True
        except Exception as e:
            log.debug("is_login: 可读性查询失败 %r", e)
        return bool(procs)

    def _db_activity_age(self) -> Optional[float]:
        """db_storage 里最近一次文件写入距今多少秒；拿不到返回 None。"""
        if not self.db_dir:
            return None
        latest = 0.0
        try:
            root = Path(self.db_dir)
            patterns = (
                "contact/contact.db", "contact/contact.db-wal",
                "message/message_*.db", "message/message_*.db-wal",
                "session/session.db", "session/session.db-wal",
                "message/message_fts.db", "message/message_fts.db-wal",
            )
            for pat in patterns:
                for p in root.glob(pat):
                    try:
                        st = p.stat()
                        if st.st_mtime > latest:
                            latest = st.st_mtime
                    except OSError:
                        continue
        except Exception:
            return None
        if latest <= 0:
            return None
        return max(0.0, time.time() - latest)

    def cleanup(self) -> None:
        self.stop_msg_stream()
        self.close_contact_conn()

    # ---------------- key 获取 ----------------
    def _hunt_keys(self) -> dict[str, str]:
        cached = self._load_cached_keys()
        if cached:
            verified = self._verify_cached(cached)
            if len(verified) == len(cached):
                log.info("使用缓存的 4.x 数据库 key（%d 个）", len(verified))
                return verified
            if verified:
                log.info("部分 key 已失效（%d/%d），重新扫描",
                         len(verified), len(cached))
        log.info("扫描微信 4.x 进程内存获取数据库 key…")
        result = hunt(self.db_dir, log=log.debug)
        mapping = {rel: info["enc_key"] for rel, info in result.mapping.items()}
        if not mapping:
            raise RuntimeError(
                "未取到微信 4.x 数据库 key。请确认微信已登录并正在运行，"
                "必要时以管理员身份启动本程序。")
        self._save_cached_keys(mapping)
        log.info("key 扫描完成：%d 个数据库", len(mapping))
        return mapping

    def _load_cached_keys(self) -> dict[str, str]:
        try:
            if self._key_cache_path.exists():
                raw = json.loads(self._key_cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {k: v for k, v in raw.items()
                            if isinstance(v, str) and len(v) == 64}
        except Exception as e:
            log.debug("读取 key 缓存失败: %s", e)
        return {}

    def _verify_cached(self, cached: dict[str, str]) -> dict[str, str]:
        from ._v4.sqlcipher import page1_hmac_ok

        ok: dict[str, str] = {}
        for rel, key_hex in cached.items():
            path = self.db_dir / rel.replace("/", os.sep)
            if not path.exists():
                continue
            try:
                page1 = path.open("rb").read(4096)
            except OSError:
                continue
            if page1_hmac_ok(bytes.fromhex(key_hex), page1):
                ok[rel] = key_hex
        return ok

    def _save_cached_keys(self, mapping: dict[str, str]) -> None:
        try:
            self._key_cache_path.write_text(
                json.dumps(mapping, indent=2), encoding="utf-8")
        except Exception as e:
            log.debug("写 key 缓存失败: %s", e)

    # ---------------- SQL（contact.db） ----------------
    def _get_contact_conn(self):
        """常驻连接（懒加载，线程安全）。失败时置 None 让下次重连。"""
        rel = next((r for r in self.keys if r.endswith("contact/contact.db")), None)
        if rel is None or self.contact_db is None:
            raise RuntimeError("contact.db key 缺失")
        if self._contact_conn is None:
            conn = sqlcipher3.connect(str(self.contact_db), check_same_thread=False)
            conn.execute(f"PRAGMA key = \"x'{self.keys[rel]}'\"")
            conn.execute("PRAGMA cipher_page_size = 4096")
            self._contact_conn = conn
        return self._contact_conn

    def _query(self, sql: str, params: tuple = (), one: bool = False):
        with self._contact_lock:
            try:
                conn = self._get_contact_conn()
                cur = conn.execute(sql, params)
                if one:
                    row = cur.fetchone()
                    return row[0] if row else None
                return cur.fetchall()
            except Exception:
                # 连接可能失效（key 轮换 / 库被锁），重建后再试一次
                try:
                    if self._contact_conn is not None:
                        self._contact_conn.close()
                except Exception:
                    pass
                self._contact_conn = None
                conn = self._get_contact_conn()
                cur = conn.execute(sql, params)
                if one:
                    row = cur.fetchone()
                    return row[0] if row else None
                return cur.fetchall()

    def close_contact_conn(self) -> None:
        with self._contact_lock:
            try:
                if self._contact_conn is not None:
                    self._contact_conn.close()
            except Exception:
                pass
            self._contact_conn = None

    # ---------------- 群 / 成员 ----------------
    def list_rooms(self, force: bool = False, ttl: float = 30.0) -> dict[str, str]:
        """群列表（带 TTL 缓存）。

        查 contact.db 的 chat_room + contact 联表，220 群约 550ms；
        /api/discover 打开群管理页就会调，不缓存会明显卡顿。
        """
        now = time.time()
        cached_at = getattr(self, "_rooms_at", 0.0)
        cached = getattr(self, "_rooms_cache", None)
        if not force and cached and now - cached_at < ttl:
            return dict(cached)

        rows = self._query(
            "SELECT r.username, c.nick_name "
            "FROM chat_room r LEFT JOIN contact c ON c.username = r.username")
        rooms = {str(rid): (name or rid) for rid, name in rows if rid}
        self._rooms_cache = rooms
        self._rooms_at = now
        return dict(rooms)

    def resolve_room_name(self, roomid: str) -> str:
        rooms = self._rooms_cache or self.list_rooms()
        return rooms.get(roomid, roomid)

    def match_rooms(self, wanted: list[str]) -> dict[str, str]:
        rooms = self.list_rooms()
        if not wanted:
            return rooms
        result: dict[str, str] = {}
        for key in wanted:
            key = (key or "").strip()
            if not key:
                continue
            if key in rooms:
                result[key] = rooms[key]
                continue
            hits = [rid for rid, name in rooms.items() if name == key]
            if not hits:
                hits = [rid for rid, name in rooms.items() if key in (name or "")]
            if len(hits) == 1:
                result[hits[0]] = rooms[hits[0]]
            elif len(hits) > 1:
                log.warning("群名 '%s' 匹配到多个群，已跳过：%s", key, hits)
            else:
                log.warning("找不到群: %s", key)
        return result

    def get_members(self, roomid: str, retries: int = 2) -> dict[str, str]:
        """群成员 {wxid: 昵称}。

        性能要点（实测 220 群）：
          · 单句三表 JOIN（chat_room ⋈ chatroom_member ⋈ name2id）≈ 29ms/群
            → 220 群启动要 ~218 秒，用户感知为「卡死」
          · 拆成「先取 member_id（走 room_id 索引）→ IN 查 name2id」≈ 1.1ms/群
            → 220 群 ~0.3 秒，快 26 倍
          · 昵称另用 IN 批量查 contact（同样避免逐群 JOIN）
        """
        last = None
        for i in range(retries):
            try:
                rows = self._query(
                    "SELECT m.member_id FROM chat_room r "
                    "JOIN chatroom_member m ON m.room_id = r.id "
                    "WHERE r.username = ?",
                    (roomid,))
                ids = [r[0] for r in rows if r[0] is not None]
                if not ids:
                    last = "空列表"
                else:
                    wxids: list[str] = []
                    for j in range(0, len(ids), 400):
                        chunk = ids[j:j + 400]
                        marks = ",".join("?" * len(chunk))
                        for (uname,) in self._query(
                            f"SELECT username FROM name2id "
                            f"WHERE rowid IN ({marks})", tuple(chunk)):
                            if uname:
                                wxids.append(str(uname))
                    if wxids:
                        names = self._names_for(wxids)
                        return {w: names.get(w, w) for w in wxids}
                    last = "name2id 无结果"
            except Exception as e:
                last = e
            if i < retries - 1:
                time.sleep(0.5 * (i + 1))
        log.warning("获取群成员失败 %s: %s", roomid, last)
        return {}

    def _names_for(self, wxids: list[str]) -> dict[str, str]:
        """批量取昵称（走内存缓存，避免 contact 全表扫描）。

        昵称可能被设成不可见字符（`\\xa0` 不间断空格、普通空格等），
        这类人在界面上会变成**空白行**，看起来像「成员漏登记」。
        这里把空白昵称过滤掉，让调用方用 wxid 兜底显示。
        """
        mem = self._contact_mem()
        out: dict[str, str] = {}
        for w in wxids:
            v = mem.get(w)
            if not v:
                continue
            nick = (v[0] or "").strip()
            if nick:
                out[w] = nick
                continue
            remark = (v[1] or "").strip()
            if remark:
                out[w] = remark
        return out

    def _contact_mem(self, ttl: float = 300.0) -> dict[str, tuple]:
        """contact 表全量载入内存。

        username → (昵称, 备注, 微信号, 头像md5, 性别, 头像URL)

        为什么要这样：contact 有 6 万+行，且 **username 没有索引**
        （只有 contact_localType），按 wxid 查询一律全表扫描约 400ms。
        而 220 群建档 / 事件补 profile 都要按 wxid 查，逐次扫会把启动拖到几分钟。
        一次性全读（约 1~2 秒）后，所有查询都是内存查找。
        """
        now = time.time()
        cached = getattr(self, "_contact_map", None)
        cached_at = getattr(self, "_contact_map_at", 0.0)
        if cached is not None and now - cached_at < ttl:
            return cached

        mem: dict[str, tuple] = {}
        try:
            rows = self._query(
                "SELECT username, nick_name, remark, alias, head_img_md5, "
                "extra_buffer, big_head_url, small_head_url FROM contact")
            for r in rows:
                u = r[0]
                if not u:
                    continue
                nick, remark, alias, md5 = r[1] or "", r[2] or "", r[3] or "", r[4] or ""
                sex = _decode_sex(r[5]) if len(r) > 5 else 0
                url = (r[6] or r[7] or "") if len(r) > 7 else ""
                mem[str(u)] = (nick, remark, alias, md5, sex, url)
            self._contact_map = mem
            self._contact_map_at = now
            n_sex = sum(1 for v in mem.values() if v[4])
            n_url = sum(1 for v in mem.values() if v[5])
            log.info("contact 表已载入内存：%d 条（性别 %d / 头像URL %d，TTL %.0fs）",
                     len(mem), n_sex, n_url, ttl)
        except Exception as e:
            log.warning("contact 载入失败: %s", e)
            if cached is not None:
                return cached
        return mem

    # ---------------- 成员档案（微信号 / 头像） ----------------
    def get_profiles(self, wxids: list[str]) -> dict[str, dict]:
        """批量取 微信号(alias) / 昵称 / 备注 / 头像 md5（走内存缓存）。

        微信只对好友和有互动的人缓存这些字段，陌生人缺失是正常的。
        """
        out: dict[str, dict] = {}
        if not wxids:
            return out
        mem = self._contact_mem()
        for w in wxids:
            v = mem.get(w)
            if not v:
                continue
            nick, remark, alias, md5 = v[0], v[1], v[2], v[3]
            sex = v[4] if len(v) > 4 else 0
            url = v[5] if len(v) > 5 else ""
            out[w] = {
                "wxid": w,
                "alias": alias,
                "nick_name": nick,
                "remark": remark,
                "head_md5": md5,
                "sex": sex,
                "head_url": url,
            }
        return out

    def _head_conn(self):
        """head_image.db 常驻连接（懒加载）。"""
        rel = next((r for r in self.keys if r.endswith("head_image/head_image.db")), None)
        if rel is None:
            return None
        if getattr(self, "_head_conn_cache", None) is None:
            db = self.db_dir / rel.replace("/", os.sep)
            if not db.is_file():
                return None
            conn = sqlcipher3.connect(str(db), check_same_thread=False)
            conn.execute(f"PRAGMA key = \"x'{self.keys[rel]}'\"")
            conn.execute("PRAGMA cipher_page_size = 4096")
            self._head_conn_cache = conn
        return self._head_conn_cache

    def get_avatars(self, wxids: list[str]) -> dict[str, bytes]:
        """批量取头像原始 JPEG 字节。缺失的人直接不出现在结果里。"""
        out: dict[str, bytes] = {}
        if not wxids:
            return out
        try:
            conn = self._head_conn()
        except Exception as e:
            log.warning("head_image.db 打开失败: %s", e)
            return out
        if conn is None:
            return out
        for i in range(0, len(wxids), 300):
            chunk = [w for w in wxids[i:i + 300] if w]
            if not chunk:
                continue
            marks = ",".join("?" * len(chunk))
            try:
                rows = conn.execute(
                    f"SELECT username, image_buffer FROM head_image "
                    f"WHERE username IN ({marks})", tuple(chunk)).fetchall()
            except Exception as e:
                log.warning("get_avatars 失败: %s", e)
                continue
            for wxid, buf in rows:
                if wxid and buf:
                    out[str(wxid)] = bytes(buf)
        return out

    def close_head_conn(self) -> None:
        conn = getattr(self, "_head_conn_cache", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._head_conn_cache = None

    # ---------------- 消息流（系统消息轮询） ----------------
    def start_msg_stream(self, rooms: Optional[list[str]] = None) -> bool:
        if not rooms:
            log.info("未指定监听群，跳过消息轮询（仍有成员 diff 兜底）")
            return False
        self._msg_rooms = list(rooms)
        # 队列要装下全部监控群的消息流，2000 在活跃时段（220 群）会丢
        self._msg_queue = queue.Queue(maxsize=10000)
        self._msg_stop = threading.Event()
        self._build_msg_targets()
        if not self._msg_targets:
            log.info("未找到这些群的消息表，仅使用成员 diff")
            return False
        self._msg_thread = threading.Thread(
            target=self._msg_poll_loop, name="v4-msg-poll", daemon=True)
        self._msg_thread.start()
        log.info("4.x 系统消息监听已开启（%d 个群，WAL 变化即时触发，兜底 %.0fs）",
                 len(self._msg_targets), self._msg_fallback_interval)
        return True

    def _msg_db_rel(self, db_path: Path) -> Optional[str]:
        try:
            rel = "message/" + db_path.name
            return rel if rel in self.keys else None
        except Exception:
            return None

    def _msg_conn(self, db_path: Path):
        rel = self._msg_db_rel(db_path)
        if rel is None:
            return None
        conn = sqlcipher3.connect(str(db_path))
        conn.execute(f"PRAGMA key = \"x'{self.keys[rel]}'\"")
        conn.execute("PRAGMA cipher_page_size = 4096")
        return conn

    def _build_msg_targets(self) -> None:
        """按目标群算 Msg_<md5(roomid)> 表，并定位所在分库。"""
        self._msg_targets = []
        if not self.db_dir:
            return
        msg_dir = self.db_dir / "message"
        table_sets: dict[Path, set[str]] = {}
        for p in sorted(msg_dir.glob("message_*.db")):
            if self._msg_db_rel(p) is None:
                continue
            try:
                conn = self._msg_conn(p)
                if conn is None:
                    continue
                try:
                    names = {r[0] for r in conn.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name LIKE 'Msg_%'")}
                finally:
                    conn.close()
                table_sets[p] = names
            except Exception as e:
                log.debug("读取 %s 表列表失败: %s", p.name, e)
        for roomid in self._msg_rooms:
            table = "Msg_" + hashlib.md5(roomid.encode()).hexdigest()
            for p, names in table_sets.items():
                if table in names:
                    # 不要 break：微信按时间把群消息分到多个 message_N.db，
                    # 同一个群在「老库」和「当前写入库」里都有同名表。
                    # 只绑第一个（通常是老库）就会永远收不到新消息 ——
                    # 实测「示例交流群」：message_0 停在 09-07，
                    # 最新消息却在 message_7（今天）。
                    self._msg_targets.append((roomid, table, p))

    # 启动时回溯最近这么久的系统消息（撤回/成员变动），单位秒。
    # 6 小时：覆盖「昨晚关机 → 今早开机」的遗漏，又不至于一次冒出太多历史事件。
    # 重复上报由 Monitor 层的 dedup_window 挡住。
    _msg_backfill_seconds = 6 * 3600.0
    _msg_backfill_limit = 300         # 最多补这么多条，防刷爆

    # ---------------- 入群消息回查（补报/轮询用） ----------------
    # 退群/踢人：微信 4.x 不存系统消息，只能靠成员比对，时间和操作人都不可知。
    # 入群：微信**会**存「X 邀请 Y 加入了群聊」/「Y 通过扫描…加入群聊」，
    #       所以补报/轮询发现有人进群时，可以回查这条消息，把真实时间和
    #       邀请人捞回来，不必退化成「检测时间 + 无操作人」。
    _JOIN_LOOKBACK = 6 * 3600.0

    def find_join_notice(self, room_id: str, name: str,
                         since: Optional[float] = None) -> Optional[dict]:
        """回查某人的入群系统消息，返回 {"ts": float, "operator": str}。

        找不到（消息已过期、群太老、或者微信没存）就返回 None，
        调用方保持「检测时间」语义，不能凭猜。
        """
        if not room_id or not name or not self.db_dir:
            return None
        cut = int((since or (time.time() - self._JOIN_LOOKBACK)))
        cache_key = (room_id, name, cut // 300)      # 5 分钟粒度，避免反复扫
        cache = getattr(self, "_join_lookup_cache", None)
        if cache is None:
            cache = self._join_lookup_cache = {}
        if cache_key in cache:
            return cache[cache_key]

        from .models import JOIN
        from .parser import normalize, parse_system_message

        table = "Msg_" + hashlib.md5(room_id.encode()).hexdigest()
        msg_dir = self.db_dir / "message"
        found: Optional[dict] = None
        for p in sorted(msg_dir.glob("message_*.db")):
            if self._msg_db_rel(p) is None:
                continue
            conn = self._msg_conn(p)
            if conn is None:
                continue
            try:
                rows = conn.execute(
                    f'SELECT create_time, message_content, WCDB_CT_message_content '
                    f'FROM "{table}" WHERE local_type=10000 AND create_time >= ? '
                    f'ORDER BY create_time DESC LIMIT 80', (cut,)).fetchall()
            except Exception:
                rows = []
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
            for ctime, content, ctype in rows:
                try:
                    text = (_decode_msg_content(content, int(ctype or 0))
                            if content else "")
                except Exception:
                    text = ""
                # 注意：「加入了群聊」不包含子串「加入群聊」（多了个「了」），
                # 两种写法都要查，否则模板消息全部漏掉（实测踩过）。
                if not text or ("加入群聊" not in text and "加入了群聊" not in text):
                    continue
                if name not in text:
                    continue
                ev = parse_system_message(text)
                if ev is None or ev.action != JOIN:
                    continue
                # 名字要对得上（系统消息里可能是群昵称/昵称，允许归一化后比较）
                if normalize(ev.name) != normalize(name) and ev.name != name:
                    continue
                found = {
                    "ts": float(ctime) if ctime else time.time(),
                    "operator": ev.operator or "",
                }
                break
            if found:
                break

        if len(cache) > 2000:                        # 简单容量控制
            cache.clear()
        cache[cache_key] = found
        return found

    def last_message_ts(self, room_id: str, wxid: str,
                        scan: int = 3000) -> Optional[float]:
        """某人最近一条发言的时间戳（退出方式旁证用）。

        微信 4.x 不记录「谁把人踢了」，只能从行为推断：
        被踢的人通常是吵架/刷屏中突然消失，主动退群的人往往早已安静。
        所以这里只取事实（最后发言时间），由上层给出「疑似」措辞。

        每次查最近 scan 条并按 wxid 前缀过滤，未命中再往前翻一页。
        """
        if not room_id or not wxid or not self.db_dir:
            return None
        table = "Msg_" + hashlib.md5(room_id.encode()).hexdigest()
        prefix = wxid + ":"
        for p in sorted((self.db_dir / "message").glob("message_*.db"), reverse=True):
            if self._msg_db_rel(p) is None:
                continue
            conn = self._msg_conn(p)
            if conn is None:
                continue
            try:
                rows = conn.execute(
                    f'SELECT create_time, message_content, WCDB_CT_message_content '
                    f'FROM "{table}" WHERE local_type=1 '
                    f'ORDER BY create_time DESC LIMIT ?', (int(scan),)).fetchall()
            except Exception:
                rows = []
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
            for ctime, content, ctype in rows:
                try:
                    text = (_decode_msg_content(content, int(ctype or 0))
                            if content else "")
                except Exception:
                    continue
                # 文本消息形如 "wxid_xxx: 内容"；也有只存内容的表
                if text.startswith(prefix) or f'fromusername="{wxid}"' in text:
                    return float(ctime) if ctime else None
        return None

    # ---------------- 群主 / 管理员 / 时段活跃发言人（疑似操作人旁证） ----------------
    _ADMIN_FLAG = 0x800

    def room_admins(self, room_id: str) -> list[dict]:
        """群主 + 管理员列表：[{wxid, name, role}]。

        chat_room.ext_buffer 是 protobuf，每个成员一条：
          field1=wxid, field2=群昵称, field3=flags, field4=邀请人
        flags & 0x800 为管理员（实测：群主 flags=0x19 不带该位，
        需单独用 chat_room.owner 判定；三个管理员都是 0x801/0x811）。
        """
        if not room_id or not self.contact_db:
            return []
        cache = getattr(self, "_admins_cache", None)
        if cache is None:
            cache = self._admins_cache = {}
        now = time.time()
        hit = cache.get(room_id)
        if hit and now - hit[0] < 120:
            return [dict(x) for x in hit[1]]
        out: list[dict] = []
        try:
            rows = self._query(
                "SELECT owner, ext_buffer FROM chat_room WHERE username = ? LIMIT 1",
                (room_id,))
        except Exception:
            rows = []
        if rows:
            owner = rows[0][0] or ""
            raw = rows[0][1] or b""
            if isinstance(raw, str):
                raw = raw.encode()
            for m in _parse_chatroom_members(raw):
                wxid = m.get("wxid") or ""
                if not wxid:
                    continue
                if wxid == owner:
                    out.append({"wxid": wxid, "name": m.get("name") or wxid,
                                "role": "owner"})
                elif (m.get("flags") or 0) & self._ADMIN_FLAG:
                    out.append({"wxid": wxid, "name": m.get("name") or wxid,
                                "role": "admin"})
        cache[room_id] = (now, out)
        return [dict(x) for x in out]

    def senders_between(self, room_id: str, since: float,
                        until: float) -> dict[str, float]:
        """(since, until] 内发过言的成员 -> 最后一条文字消息时间戳。

        用 real_sender_id 映射 Name2Id.rowid 拿 wxid，不依赖消息文本前缀
        （好友发的消息文本里没有 "wxid:" 前缀，前缀解析会漏）。
        """
        if not room_id or not self.db_dir:
            return {}
        table = "Msg_" + hashlib.md5(room_id.encode()).hexdigest()
        out: dict[str, float] = {}
        for p in sorted((self.db_dir / "message").glob("message_*.db"), reverse=True):
            if self._msg_db_rel(p) is None:
                continue
            conn = self._msg_conn(p)
            if conn is None:
                continue
            rows = []
            try:
                has = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,)).fetchone()
                if has:
                    id2name = {r[0]: r[1] for r in conn.execute(
                        "SELECT rowid, user_name FROM Name2Id").fetchall()}
                    rows = conn.execute(
                        f'SELECT create_time, real_sender_id, message_content, '
                        f'WCDB_CT_message_content FROM "{table}" '
                        f'WHERE local_type=1 AND create_time > ? AND create_time <= ? '
                        f'ORDER BY create_time', (int(since), int(until))).fetchall()
                    for ctime, sid, content, ctype in rows:
                        who = id2name.get(sid) or ""
                        if not who:
                            try:
                                text = (_decode_msg_content(content, int(ctype or 0))
                                        if content else "")
                            except Exception:
                                text = ""
                            m = re.match(r"^([A-Za-z0-9_@.\-]+):", text)
                            who = m.group(1) if m else ""
                        if who and ctime and (who not in out or float(ctime) > out[who]):
                            out[who] = float(ctime)
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        return out

    def _backfill_recent(self, watermarks: dict[tuple, int]) -> None:
        """启动时补报最近一段时间内的系统消息（撤回 / 成员变动）。

        解决「刚在微信里撤回完才打开程序 → 什么都看不到」。
        只补系统消息 + 限制条数，去抖在 Monitor 层兜底。

        注意：同一个表名可能出现在多个 message_N.db 里，所以索引必须是
        (db, table) 二元组，不能只用 table。
        """
        window = float(getattr(self, "_msg_backfill_seconds", 1800))
        since = int(time.time()) - int(window)
        if since <= 0:
            return
        budget = int(getattr(self, "_msg_backfill_limit", 120))
        found = 0

        # 按 db 分组：602 个目标如果逐个开关 SQLCipher 连接要 20 秒，
        # 复用连接后只开 8 次（实测 20s → 1s 级）。
        by_db: dict[Path, list[tuple[str, str]]] = {}
        for roomid, table, db in self._msg_targets:
            by_db.setdefault(db, []).append((roomid, table))

        for db, items in by_db.items():
            if found >= budget or (self._msg_stop and self._msg_stop.is_set()):
                break
            # 最近 window 内没被写过的 db 直接跳过（省掉整库解密）
            try:
                if db.stat().st_mtime < since - 60:
                    continue
            except OSError:
                continue
            conn = self._msg_conn(db)
            if conn is None:
                continue
            try:
                for roomid, table in items:
                    if found >= budget or (
                            self._msg_stop and self._msg_stop.is_set()):
                        break
                    try:
                        rows = conn.execute(
                            f'SELECT local_id, server_id, local_type, create_time, '
                            f'message_content, WCDB_CT_message_content FROM "{table}" '
                            f'WHERE local_type IN (10000, 10002) AND create_time >= ? '
                            f'ORDER BY local_id DESC LIMIT 40', (since,)).fetchall()
                    except Exception:
                        continue
                    for lid, sid, ltype, ctime, content, ctype in rows:
                        if found >= budget:
                            break
                        try:
                            # 用真实 CT 解压标记，不能硬编码
                            text = (_decode_msg_content(content, int(ctype or 0))
                                    if content else "")
                        except Exception:
                            text = ""
                        if not text:
                            continue
                        if "撤回" not in text and not _looks_like_member_change(text):
                            continue

                        # 回溯补报时 msgs 缓冲是空的（程序当时没运行），
                        # Monitor 反查必然失败。这里顺带把原消息取出来，
                        # 直接塞进通知里，避免整批「原文未捕获」。
                        if ("撤回" in text and "撤回了一条消息" not in text
                                and "revokemsg" in text):
                            try:
                                done = self._resolve_bare_recall(
                                    db, table, int(lid), {})
                            except Exception:
                                done = None
                            if done is not None:
                                orig, notice = done
                                orig.roomid = roomid
                                notice.roomid = roomid
                                # 时间必须用消息本身的 create_time：
                                # 回溯补报若用 time.time()，6 小时窗口内的
                                # 十几条撤回会全被记成同一个「程序启动时刻」，
                                # 事后既看不出真实时间，也无法按时间反查原消息。
                                if ctime:
                                    notice.ts = int(ctime)
                                # notice.recall_original 已在 _resolve_bare_recall 里格式化好
                                # 原文入队供缓冲（时间用原消息时间）
                                try:
                                    self._msg_queue.put_nowait(orig)
                                except Exception:
                                    pass
                                try:
                                    self._msg_queue.put_nowait(notice)
                                    found += 1
                                except Exception:
                                    pass
                                continue

                        try:
                            self._msg_queue.put_nowait(V4Msg(
                                type=int(ltype) if ltype else 10000,
                                content=text,
                                roomid=roomid,
                                sender="",
                                ts=int(ctime) if ctime else int(time.time()),
                                # 系统消息多半没有 server_id，用「表名:local_id」
                                # 兜底，保证 msg_id 稳定可去重。
                                msg_id=str(sid or f"{table}:{lid}"),
                            ))
                            found += 1
                        except Exception:
                            pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        if found:
            log.info("启动回溯：补入 %d 条近期系统消息（窗口 %.0f 秒）", found, window)

    def _db_sig(self, db: Path) -> tuple:
        """(mtime_ns, size) of db + -wal，用来检测微信是否写入新消息。"""
        sig = []
        for p in (db, Path(str(db) + "-wal")):
            try:
                st = p.stat()
                sig.append((st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append((0, 0))
        return tuple(sig)

    def _msg_poll_loop(self) -> None:
        """WAL 文件变化触发查询：微信落盘新消息后 0.3 秒内即可捕获。

        不做固定间隔轮询：平时只 stat 两三个文件（开销近零），
        每 30 秒做一次兜底全扫，防止 WAL checkpoint 漏检。

        捕获范围：全部新消息（供撤回原文缓冲），其中
        - type=10000 成员变动（退出/移出）→ 入队
        - 撤回通知（"xx" 撤回了一条消息 / revokemsg）→ 入队
        其余消息也入队，由 Monitor 写入原文缓冲（撤回后本地原行会被清掉）。
        """
        # watermark 必须按 (db, table) 索引：同一个表名可能同时存在于
        # 多个 message_N.db（微信按时间分库），只按 table 会互相覆盖。
        watermarks: dict[tuple, int] = {}
        for _roomid, table, db in self._msg_targets:
            key = (db, table)
            if key in watermarks:
                continue
            try:
                rows = self._msg_query(
                    db, f'SELECT local_id FROM "{table}" '
                        "ORDER BY local_id DESC LIMIT 1")
                watermarks[key] = int(rows[0][0]) if rows else 0
            except Exception:
                watermarks[key] = 0

        # 启动回溯：把「最近 _msg_backfill_seconds 内」的撤回/成员变动补一遍，
        # 避免「刚撤回完才打开程序 → 什么都看不到」。去抖在 Monitor 层兜底，
        # 重复上报会被 seen_recently 挡掉。
        try:
            self._backfill_recent(watermarks)
        except Exception as e:
            log.debug("启动回溯失败: %s", e)

        # 关键优化：多个群共享同一个 message_N.db。按 db 去重后再 stat，
        # 否则 220 个群 × 2 个文件 × (1/0.3s) ≈ 1467 次 stat/秒，CPU 会爆表。
        unique_dbs = {db for _rid, _t, db in self._msg_targets}
        sigs = {db: self._db_sig(db) for db in unique_dbs}
        last_full = 0.0

        while not (self._msg_stop and self._msg_stop.is_set()):
            now = time.time()
            dirty: set = set()
            for db in unique_dbs:
                sig = self._db_sig(db)
                if sig != sigs.get(db):
                    sigs[db] = sig
                    dirty.add(db)

            force_full = (now - last_full) >= self._msg_fallback_interval
            if not dirty and not force_full:
                if self._msg_stop is not None:
                    self._msg_stop.wait(self._msg_watch_interval)
                continue
            if force_full:
                last_full = now

            # 按 db 分组复用连接：602 个目标逐个开关连接会在每次兜底全扫时
            # 造成明显 CPU/IO 浪费。
            by_db: dict[Path, list[tuple[str, str]]] = {}
            for roomid, table, db in self._msg_targets:
                by_db.setdefault(db, []).append((roomid, table))

            for db, items in by_db.items():
                if dirty and not force_full and db not in dirty:
                    continue
                conn = self._msg_conn(db)
                if conn is None:
                    continue
                try:
                    self._process_db(conn, db, items, watermarks)
                except Exception as e:
                    log.debug("处理 %s 失败: %s", db.name, e)
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

            if self._msg_stop is not None:
                self._msg_stop.wait(0.3)

    def _process_db(self, conn, db: Path, items: list[tuple[str, str]],
                    watermarks: dict) -> None:
        """处理单个 message db 里属于它的所有 (roomid, table)。"""
        for roomid, table in items:
            wkey = (db, table)
            last = watermarks.get(wkey, 0)
            try:
                rows = conn.execute(
                    f'SELECT local_id, server_id, local_type, real_sender_id, '
                    f'create_time, message_content, WCDB_CT_message_content '
                    f'FROM "{table}" WHERE local_id > ? '
                    f"ORDER BY local_id ASC LIMIT 100",
                    (last,)).fetchall()
            except Exception as e:
                log.debug("查询 %s 失败: %s", table, e)
                continue
            if not rows:
                continue
            watermarks[wkey] = max(
                watermarks.get(wkey, 0), max(int(r[0]) for r in rows))

            # 批量解析发送者 wxid（real_sender_id → name2id.username）
            sender_ids = {int(r[3]) for r in rows if r[3]}
            id_map: dict[int, str] = {}
            if sender_ids:
                try:
                    marks = ",".join("?" * len(sender_ids))
                    for row_id, username in self._query(
                            f"SELECT rowid, username FROM name2id WHERE rowid IN ({marks})",
                            tuple(sender_ids)):
                        id_map[int(row_id)] = username or ""
                except Exception:
                    id_map = {}
            # tmessage 是微信给「当前登录用户」的内部代号，统一映射成自己
            _me = self._my_wxid()
            if _me:
                for _k, _v in list(id_map.items()):
                    if _v == "tmessage":
                        id_map[_k] = _me

            for local_id, server_id, mtype, real_sender, create_time, content, ct in rows:
                text = _decode_msg_content(content, ct)
                if not text:
                    continue
                is_member_change = (
                    mtype in (10000, 10002)
                    and ("退出" in text or "移出" in text or "移除了" in text))
                is_recall = ("撤回了一条消息" in text) or ("revokemsg" in text)

                # 新版微信的撤回通知可能只有
                #   <sysmsg type="revokemsg"><content>👆👆以上消息被撤回了👆👆</content>
                # 既没昵称也没 newmsgid —— 直接从这条读不出「谁撤回了什么」。
                # 解决办法：原消息就紧挨在它前面，取 local_id 更小的最近一条
                # 非系统消息，从中拿到发送者 wxid 和原文，再拼成标准格式入队。
                if is_recall and "撤回了一条消息" not in text:
                    fixed = self._resolve_bare_recall(
                        db, table, int(local_id), id_map)
                    if fixed is not None:
                        orig, notice = fixed
                        orig.roomid = roomid
                        notice.roomid = roomid
                        if self._msg_queue is not None:
                            for m in (orig, notice):
                                try:
                                    self._msg_queue.put_nowait(m)
                                except queue.Full:
                                    break
                        continue   # 已转换，跳过原始 revokemsg

                if not (is_member_change or is_recall):
                    # 普通消息也要入队（Monitor 写原文缓冲，供撤回反查）
                    if mtype in (10000, 10002):
                        # 其它系统消息（拍一拍等）不入缓冲不入队
                        continue
                # 发送者取法：**内容前缀才是权威的**。
                # 实测该群 25/25 条消息的 "wxid_xxx:\n" 前缀都能对上成员表，
                # 而 real_sender_id 经 name2id.rowid 映射 0/25 命中 ——
                # 它是每个 message_N.db 内部的索引，不是全局 name2id 的 rowid。
                # 只有自己发的消息没有前缀，此时 real_sender_id 指向 tmessage。
                sender = ""
                pm = _RE_SENDER_PREFIX.match(text)
                if pm:
                    sender = pm.group(1)
                elif real_sender:
                    wx2, is_me2 = self._sender_wxid(real_sender, id_map)
                    if is_me2:
                        sender = wx2
                msg = V4Msg(
                    type=mtype,
                    content=text[:4000],
                    roomid=roomid,
                    sender=sender,
                    ts=int(create_time or 0),
                    msg_id=str(server_id or f"{table}:{local_id}"),
                )
                if self._msg_queue is not None:
                    try:
                        self._msg_queue.put_nowait(msg)
                    except queue.Full:
                        pass

    def _resolve_bare_recall(self, db: Path, table: str, local_id: int,
                             id_map: dict) -> Optional[tuple]:
        """把「无昵称 revokemsg」还原成 (原消息, 标准撤回通知)。

        微信新版撤回通知可能只含 <content>👆👆以上消息被撤回了👆👆</content>，
        没有任何发送者信息。原消息通常紧挨在前面（local_id 更小），
        从中可拿到发送者 wxid 和原文。

        返回 None 表示无法还原（调用方按原样处理）。
        """
        try:
            rows = self._msg_query(
                db,
                f'SELECT local_id, real_sender_id, create_time, '
                f'WCDB_CT_message_content, message_content FROM "{table}" '
                f'WHERE local_id < ? AND local_type NOT IN (10000, 10002) '
                f'ORDER BY local_id DESC LIMIT 1', (local_id,))
        except Exception:
            return None
        if not rows:
            return None

        pid, psid, pct, pctype, pcontent = rows[0]
        body = _decode_msg_content(pcontent, int(pctype or 0)) if pcontent else ""
        if not body:
            return None

        # 群消息内容形如 "wxid_xxx:\n正文"；但**自己发的消息没有这个前缀**，
        # 所以前缀取不到时必须回落到 real_sender_id。
        sender_wxid = ""
        is_me = False
        text = body
        if ":" in body[:64]:
            head, rest = body.split(":", 1)
            if head.startswith("wxid_") or "@" in head or "-" in head or head.isalnum():
                sender_wxid = head.strip()
                text = rest.lstrip("\n")
        if not sender_wxid:
            # 独立查 name2id，不依赖调用方传入的 id_map（前一条消息的
            # 发送者未必在本批 rows 里，早期版本因此把「自己」丢成「某成员」）
            sender_wxid, is_me = self._sender_wxid(psid, id_map)
        else:
            me = self._my_wxid()
            is_me = bool(me) and sender_wxid == me

        # 昵称：自己 → 「我」；他人 → 备注 → 昵称 → wxid
        nick = ""
        if is_me:
            nick = "我"
        elif sender_wxid:
            try:
                prof = self._contact_mem().get(sender_wxid)
                if prof:
                    nick = prof[1] or prof[0] or ""
            except Exception:
                nick = ""
            if not nick:
                nick = sender_wxid
        else:
            nick = "未知成员"

        orig = V4Msg(
            type=int(pctype or 1),          # 保留真实类型，供元信息格式化
            content=text[:4000],
            roomid="",                      # 由调用方补
            sender=sender_wxid,
            sender_name=nick,
            ts=int(pct or 0),
            msg_id=f"{table}:{pid}",
        )
        # 原文摘要：图片/视频/文件等按类型转成「[图片] 65×144 3KB」，
        # 避免回溯补报时界面上出现整段 XML。
        try:
            from .msgdesc import describe_msg_content
            summary = describe_msg_content(int(pctype or 1), text)
        except Exception:
            summary = text[:4000]
        notice = V4Msg(
            type=10000,
            content=f'"{nick}" 撤回了一条消息',
            roomid="",
            sender=sender_wxid,
            sender_name=nick,
            ts=int(time.time()),
            msg_id=f"{table}:{local_id}",
            recall_original=summary,
        )
        return orig, notice

    def _msg_query(self, db_path: Path, sql: str, params: tuple = ()):
        conn = self._msg_conn(db_path)
        if conn is None:
            return []
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def running(self) -> bool:
        return bool(self._msg_thread and self._msg_thread.is_alive())

    def get_msg(self) -> Optional[V4Msg]:
        if self._msg_queue is None:
            return None
        try:
            return self._msg_queue.get(timeout=0.5)
        except queue.Empty:
            return None

    def stop_msg_stream(self) -> None:
        if self._msg_stop is not None:
            self._msg_stop.set()
