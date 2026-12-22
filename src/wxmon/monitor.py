"""监控主逻辑：事件驱动 + 全量轮询兜底。"""
from __future__ import annotations

import logging
import re
import signal
import threading
import time
from typing import Callable, Optional

from .models import (
    LEAVE, KICK, SELF_LEAVE, JOIN, RECALL, UNKNOWN,
    MemberEvent, SystemEvent,
)
from .notifier import Notifier
from .msgdesc import describe_msg_content
from .parser import looks_like_member_change, normalize, parse_system_message
from .storage import Store
from .wxclient_factory import create_wx_client

log = logging.getLogger("wxmon")

# 微信系统消息类型
SYS_MSG_TYPES = (10000, 10002)
EXIT_ACTIONS = (LEAVE, KICK, SELF_LEAVE)

# 撤回通知：4.x 为 '"昵称" 撤回了一条消息'（type=10000）；
# 3.9 revokemsg XML 里 replacemsg 也是这个句式。
# 注意：微信可能用英文直引号 " ，也可能用中文全角引号 “ ” —— 都
# 必须匹配，否则中文引号的撤回会漏（实测确实出现过）。
RECALL_NOTICE_RE = re.compile(
    r'["\u201c]([^"\u201d]+)["\u201d]\s*撤回了一条消息')


class Monitor:
    def __init__(self, cfg, wx_client=None,
                 on_event: Optional[Callable[[MemberEvent], None]] = None):
        self.cfg = cfg
        self.store = Store(cfg.db_path)
        self.notifier = Notifier(cfg.notify)
        self.wx = wx_client                      # 可注入（demo / 测试）
        self.on_event = on_event
        self.rooms: dict[str, str] = {}          # roomid -> 群名
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._threads: list[threading.Thread] = []
        self._notify_enabled = True
        self.last_error: Optional[str] = None
        self.started_at: Optional[float] = None
        self.last_poll_at: float = 0.0
        self._last_prune: float = 0.0

    # ---------------- 启动 ----------------
    def start(self, block: bool = True) -> None:
        if self.wx is None:
            log.info("连接微信客户端…")
            self.wx = create_wx_client(self.cfg.wcf)
            self.wx.connect()

        if not self.wx.is_login():
            # 微信未登录时不要直接抛异常退出：
            #   1. 用户可能先打开软件再登录微信，等一等就好；
            #   2. 抛 RuntimeError 在桌面端会被吞成「直接退出」，
            #      用户连界面都看不到，不知道发生了什么。
            # 处理：打个黄字警告，继续走 UI，状态接口会显示「未连接」，
            # 轮询/事件流也会跳过实际数据拉取（get_members 会返回空）。
            log.warning("微信未登录（进程未运行或长时间未写库）。"
                        "界面将显示未连接；登录微信后会自动恢复。")

        configured_rooms = list(getattr(self.cfg.monitor, "rooms", []) or [])
        if configured_rooms:
            self.rooms = self.wx.match_rooms(configured_rooms)
            if not self.rooms:
                raise RuntimeError(
                    "配置里的群都没匹配上。请检查 monitor.rooms 里的群名/roomid")
        else:
            # 未配置监控群：群少时沿用「留空=全部」，群多（4.x 常见 200+）
            # 不自动全选——等用户在 Web 界面「管理群」里点选，避免启动即建档上百个群
            all_rooms = self.wx.list_rooms()
            if len(all_rooms) > 30:
                log.warning(
                    "未配置监控群，共发现 %d 个群。请在 Web 界面「管理群」里选择要监控的群",
                    len(all_rooms))
                self.rooms = {}
            else:
                self.rooms = all_rooms
        if self.rooms:
            log.info("监控 %d 个群：", len(self.rooms))
            for rid, name in self.rooms.items():
                log.info("  - %s  %s", name, rid)
                self.store.upsert_room(rid, name)
        else:
            log.info("暂无监控群，等待在 Web 界面选择")

        # 建档放到后台：群多时（4.x 常见 200+ 群）不应阻塞 Web 控制台启动
        self._boot_done = threading.Event()

        def _boot_job():
            try:
                self._bootstrap_snapshots()
            except Exception:
                log.exception("初始建档异常")
            finally:
                self._boot_done.set()

        self._spawn(_boot_job, "bootstrap")

        if self.cfg.monitor.event_driven:
            self._spawn(self._event_loop, "event-loop")
        if self.cfg.monitor.poll_interval > 0:
            self._spawn(self._poll_loop, "poll-loop")

        self.started_at = time.time()
        log.info("监控已启动。")

        if block:
            self._block_until_stopped()

    def _spawn(self, target, name: str) -> None:
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        self._threads.append(t)

    def _bootstrap_snapshots(self) -> None:
        """建立/校验初始快照。首次静默建档，之后补报停机期间的变化。

        注意：这里**不做** profile（微信号/头像）回填 —— 220 个群各查一次
        contact 表会把启动 CPU 打满几十秒到几分钟，用户感知为「卡死」。
        profile 由事件到达时按需补齐（`_on_message`）或离线脚本
        `scripts/backfill_profiles.py` 处理。
        """
        report = getattr(self.cfg.monitor, "report_startup_changes", True)
        for rid, rname in self.rooms.items():
            if self._stop.is_set():
                break
            new = self.wx.get_members(rid)
            if not new:
                log.warning("群 %s 成员列表拉取失败，跳过快照", rname)
                continue
            old = self.store.load_members(rid)
            if not old or not self.store.is_baselined(rid):
                self.store.replace_members(rid, new)
                self.store.mark_baselined(rid)
                log.info("群 %s 首次建档，成员 %d 人", rname, len(new))
                continue
            gone = [(w, old[w]) for w in old if w not in new]
            came = [(w, new[w]) for w in new if w not in old]
            if gone or came:
                log.info("群 %s 停机期间变化：离开 %d，进群 %d", rname, len(gone), len(came))
                if report:
                    only_exit = bool(getattr(self.cfg.monitor, "only_exit", False))
                    # 启动补报是「兜底」：同一件事可能已被回溯补报过
                    #（回溯按消息时间记，启动按当前时间记，两者能差几十分钟
                    #  甚至数小时：一个群 6 小时回溯窗口内的事件全会被补，
                    #  程序隔了几小时再启动时，上一批的 ts 与本批能差 6 小时）。
                    # 所以窗口要与回溯窗口一致（6 小时），否则同一件事
                    # 会被记两条（event 一条 + startup 一条）。
                    win = 6 * 3600.0
                    for w, n in gone:
                        self._emit(rid, rname, LEAVE, w, n, source="startup",
                                   dedup_window=win, ts_exact=False)
                    # only_exit 要与事件/轮询两条路径保持一致：
                    # 三路都尊重同一个开关，否则会出现「重启才看到入群」的怪现象。
                    if not only_exit:
                        for w, n in came:
                            self._emit_join(rid, rname, w, n, source="startup",
                                            dedup_window=win)
            self.store.replace_members(rid, new)
        log.info("启动快照校验完成（%d 个群）", len(self.rooms))

    # ---------------- 事件驱动 ----------------
    def _event_loop(self) -> None:
        if not self.wx.start_msg_stream(list(self.rooms.keys())):
            log.error("消息接收开启失败，事件驱动不可用")
            return
        log.info("系统消息监听已开启")
        while not self._stop.is_set() and self.wx.running():
            msg = self.wx.get_msg()
            if msg is None:
                time.sleep(0.05)
                continue
            try:
                self._on_message(msg)
            except Exception:
                log.exception("处理消息异常")

    def _on_message(self, msg) -> None:
        roomid = getattr(msg, "roomid", "") or ""
        content = getattr(msg, "content", "") or ""
        if not roomid or roomid not in self.rooms or not content:
            return
        mtype = getattr(msg, "type", -1)
        # 消息自身的 create_time；回溯补报时靠它保留真实发生时间
        msg_ts = float(getattr(msg, "ts", 0) or 0)
        # 源消息唯一 ID：回溯补报反复读同一批老消息，靠它跨重启去重
        msg_id = str(getattr(msg, "msg_id", "") or "")
        recall_on = bool(getattr(self.cfg.monitor, "recall_monitoring", False))

        # ① 撤回通知：4.x '"昵称" 撤回了一条消息'（type=10000），
        #    3.9 revokemsg XML 同句式（type=10002）
        m = RECALL_NOTICE_RE.search(content)
        if m or "revokemsg" in content:
            if m and recall_on:
                self._handle_recall(roomid, m.group(1), content)
            elif recall_on:
                # 「无昵称 revokemsg」在客户端层已还原成标准格式；
                # 若还走到这里，说明还原失败了，但仍可能带着原文提示。
                hint = getattr(msg, "recall_original", "") or ""
                sender_name = getattr(msg, "sender_name", "") or ""
                if sender_name or hint:
                    self._handle_recall(
                        roomid, sender_name or "未知", content, hint=hint)
            return

        # ② 普通消息 → 原文缓冲（撤回后微信会把原行清掉，必须先抓）
        #    关闭撤回监听时不缓冲，省 DB 写入
        if recall_on and mtype not in SYS_MSG_TYPES:
            try:
                self.store.save_msg(
                    roomid,
                    str(getattr(msg, "msg_id", "") or getattr(msg, "id", "") or ""),
                    float(getattr(msg, "ts", 0) or time.time()),
                    getattr(msg, "sender", "") or "",
                    # 昵称也要存：无昵称 revokemsg 被还原后，撤回方可能只有
                    # 昵称能对上（wxid 已从原消息提取，两者都存更稳）
                    getattr(msg, "sender_name", "") or "",
                    mtype, str(content)[:4000])
            except Exception:
                pass
            self._maybe_prune()
            return

        # ③ 系统消息：成员变动
        if mtype not in SYS_MSG_TYPES or not looks_like_member_change(content):
            return
        ev = parse_system_message(content)
        if ev is None:
            return
        log.debug("系统消息 [%s] %s", self.rooms[roomid], ev)
        # 带上消息自身的 create_time：回溯补报时若用「处理时刻」，
        # 6 小时窗口内的十几条事件会全被记成同一个启动时间。
        self._handle_member_event(roomid, ev, msg_ts=float(msg_ts or 0),
                                  msg_id=msg_id)

    def _maybe_prune(self) -> None:
        """原文缓冲保留 48h / 每群 300 条，每 30 分钟清一次。"""
        now = time.time()
        if now - getattr(self, "_last_prune", 0.0) > 1800:
            self._last_prune = now
            try:
                self.store.prune_msgs()
            except Exception:
                pass

    def _handle_recall(self, roomid: str, who: str, content: str,
                       hint: str = "") -> None:
        """撤回事件：按（群, 群昵称→wxid, 时间窗）反查原文并上报。"""
        rname = self.rooms.get(roomid) or self.store.get_room_name(roomid) or roomid
        wxid: Optional[str] = None
        try:
            members = self.store.load_members(roomid)
            for w, n in members.items():
                if n == who or normalize(n) == normalize(who):
                    wxid = w
                    break
        except Exception:
            members = {}
        original = ""
        # 回溯补报的通知自带原文：程序没运行的那段时间 msgs 缓冲是空的，
        # 靠下面反查必然拿到空，优先用通知里带的内容。
        if hint:
            original = hint
        if not original:
            try:
                row = self.store.find_original_for_recall(roomid, wxid or "", who)
                if row is not None:
                    # 图片/视频/语音/文件等消息 content 是原始 XML，
                    # 直接展示会看到 <img aeskey=...> 这类标签，
                    # 按 mtype 转成「[图片]」「[文件] 报告.pdf」再上报。
                    try:
                        original = describe_msg_content(
                            int(row["mtype"] or 1), row["content"] or "")
                    except Exception:
                        original = row["content"] or ""
            except Exception:
                original = ""
        raw = original or "（原文未捕获：撤回太快，或程序当时未运行）"
        self._emit(roomid, rname, RECALL, wxid, who or "未知",
                   raw=raw, source="event", resolved=wxid is not None)
        log.info("[%s] 撤回消息 %s", rname, who)

    def _handle_member_event(self, roomid: str, ev: SystemEvent,
                             msg_ts: float = 0.0, msg_id: str = "") -> None:
        rname = self.rooms.get(roomid) or self.store.get_room_name(roomid) or roomid
        if ev.action == SELF_LEAVE:
            log.warning("机器人账号已被退出群 %s", rname)
            self._emit(roomid, rname, SELF_LEAVE, getattr(self.wx, "self_wxid", ""),
                       "本账号", source="event", ts=msg_ts, msg_id=msg_id,
                       dedup_window=(6 * 3600.0 if msg_ts and (time.time() - msg_ts) > 180
                                     else None))
            return
        if ev.action == UNKNOWN:
            return
        if self.cfg.monitor.only_exit and ev.action not in (LEAVE, KICK):
            return

        # 给微信一点同步时间，再去拉最新成员列表
        time.sleep(max(0.0, self.cfg.monitor.settle_delay))
        old = self.store.load_members(roomid)
        new = self.wx.get_members(roomid)
        if new:
            self._cache_profiles(roomid, new)

        wxid: Optional[str] = None
        name = ev.name
        came: list[tuple[str, str]] = []
        matched_wxid: Optional[str] = None

        if new:
            gone = [(w, old[w]) for w in old if w not in new]
            came = [(w, new[w]) for w in new if w not in old]

            # 候选池要按动作选：入群的人在 came 里，退群的人在 gone 里。
            # 早先固定只查 gone，导致所有 join 事件的 wxid 都是 None
            # （没有 wxid 就拿不到头像，界面只剩首字母）。
            pool = came if ev.action == JOIN else gone
            for w, n in pool:
                if n == ev.name or normalize(n) == normalize(ev.name):
                    wxid, name = w, n
                    matched_wxid = w
                    break
            # 回溯补报兜底：历史 join 事件处理时，快照往往已是最新
            #（启动建档先跑完），人已在 came 之外了，只能在当前成员里找。
            if wxid is None and ev.action == JOIN:
                for w, n in new.items():
                    if n == ev.name or normalize(n) == normalize(ev.name):
                        wxid, name = w, n
                        matched_wxid = w
                        break
            if wxid is None and len(pool) == 1 and ev.action in (
                    LEAVE, KICK, JOIN):
                wxid, name = pool[0]
                matched_wxid = pool[0][0]

            if gone or came:
                self.store.replace_members(roomid, new)

        # 去重窗口按来源分流：
        #   实时事件（msg_ts 就是现在）→ 默认 120 秒，保留对抖动的合并
        #   回溯补报（msg_ts 是几小时前）→ 6 小时，覆盖 poll/startup 记的同一件事
        #     这两个来源的 ts 差几分钟到几小时，120 秒窗口完全拦不住，
        #     结果是每次重启同一件入群/退群被记两条（踩过：11 组重复）。
        dedup_win: Optional[float] = None
        now_ts = time.time()
        if msg_ts and (now_ts - msg_ts) > 180:
            dedup_win = 6 * 3600.0

        self._emit(roomid, rname, ev.action, wxid, name,
                   operator=ev.operator, raw=ev.raw, source="event",
                   resolved=wxid is not None, ts=msg_ts, msg_id=msg_id,
                   dedup_window=dedup_win)

        # 补报成员 diff 里发现、但系统消息没提到的新成员（防止漏报）。
        # 已被上面那条主事件覆盖的人要跳过，否则同一个人会报两次。
        if new and not self.cfg.monitor.only_exit:
            for w, n in came:
                if w == matched_wxid:
                    continue
                self._emit(roomid, rname, JOIN, w, n, source="event",
                           ts=msg_ts, msg_id=f"{msg_id}:{w}",
                           dedup_window=dedup_win)

    # ---------------- 轮询兜底 ----------------
    def _poll_loop(self) -> None:
        interval = max(10, int(self.cfg.monitor.poll_interval))
        log.info("成员轮询兜底已开启，间隔 %ds", interval)
        # 等初始建档完成，避免把未建档的群误判成「全员退群」
        boot = getattr(self, "_boot_done", None)
        while boot is not None and not boot.is_set() and not self._stop.is_set():
            self._stop.wait(0.5)
        tick = 0
        while not self._stop.wait(interval):
            try:
                self.poll_once()
            except Exception:
                log.exception("轮询异常")
            # 每 5 轮（默认约 25 分钟）同步一次群列表：
            # 群改名、退出的群、以及用户新加入的群
            tick += 1
            if tick >= 5:
                tick = 0
                try:
                    self.sync_rooms()
                except Exception:
                    log.exception("群列表同步异常")

    def sync_rooms(self) -> dict:
        """重新扫描微信群列表，同步改名 / 已退出 / 新加入的群。

        - 改名：更新 self.rooms + rooms 表
        - 已退出/解散：从监控移除（历史事件保留）
        - 新加入：仅当配置为「全部群」模式（monitor.rooms 为空）时自动纳入，
          否则留给用户在「群聊管理」页勾选，避免擅自扩大监控范围。

        返回 {"renamed": [...], "removed": [...], "added": [...]}
        """
        out = {"renamed": [], "removed": [], "added": []}
        try:
            latest = self.wx.list_rooms(force=True)
        except Exception as e:
            log.debug("同步群列表失败: %s", e)
            return out
        if not latest:
            return out

        configured = list(getattr(self.cfg.monitor, "rooms", []) or [])
        auto_all = not configured

        # 改名 + 新群
        for rid, name in latest.items():
            old = self.rooms.get(rid)
            if old is None:
                if auto_all:
                    self.rooms[rid] = name
                    self.store.upsert_room(rid, name)
                    out["added"].append((rid, name))
                continue
            if name and old != name:
                self.rooms[rid] = name
                self.store.upsert_room(rid, name)
                out["renamed"].append((rid, old, name))

        # 已退出 / 已解散
        # 保守策略：微信库偶发读不全时不要立刻删群，连续 3 次同步都缺失才移除，
        # 避免把正常监控的群误删（误删会导致成员快照丢失、下次重建）。
        miss = getattr(self, "_room_miss", None)
        if miss is None:
            miss = self._room_miss = {}
        for rid in list(self.rooms):
            if rid in latest:
                miss.pop(rid, None)
                continue
            n = miss.get(rid, 0) + 1
            miss[rid] = n
            if n < 3:
                log.debug("群 %s 未出现在最新列表（第 %d 次），暂不移除", rid, n)
                continue
            name = self.rooms.pop(rid)
            miss.pop(rid, None)
            self.store.remove_room(rid)
            out["removed"].append((rid, name))

        if out["renamed"] or out["removed"] or out["added"]:
            log.info("群列表同步：新增 %d，改名 %d，移除 %d",
                     len(out["added"]), len(out["renamed"]), len(out["removed"]))
            for rid, old, new in out["renamed"][:5]:
                log.info("  改名 %s → %s", old, new)
            for rid, name in out["removed"][:5]:
                log.info("  移除 %s（已退出或解散）", name)
            for rid, name in out["added"][:5]:
                log.info("  新增 %s", name)
        return out

    def poll_once(self) -> int:
        """对每个群做一次全量 diff，返回产生的事件数。"""
        try:
            return self._poll_once_inner()
        finally:
            self.last_poll_at = time.time()

    def _poll_once_inner(self) -> int:
        count = 0
        for rid, rname in list(self.rooms.items()):
            if self._stop.is_set():
                break
            new = self.wx.get_members(rid)
            if not new:
                continue
            old = self.store.load_members(rid)
            if not old:
                self.store.replace_members(rid, new)
                continue
            gone = [(w, old[w]) for w in old if w not in new]
            came = [(w, new[w]) for w in new if w not in old]
            if not gone and not came:
                continue
            self.store.replace_members(rid, new)
            # 轮询与回溯/启动补报会看到同一件事：
            #   poll   记录时用「当前时刻」，且没有 msg_id（成员 diff 拿不到）
            #   event  记录时用「消息真实时间」，两者能差几分钟到几小时
            # 120 秒的默认窗口拦不住，唯一索引也因 msg_id 为空而失效。
            # 这里统一用 6 小时窗口兜住跨来源重复。
            win = 6 * 3600.0
            for w, n in gone:
                count += int(self._emit(rid, rname, LEAVE, w, n, source="poll",
                                        dedup_window=win, ts_exact=False))
                self._record_activity_gap(rid, w, n)
            if not self.cfg.monitor.only_exit:
                for w, n in came:
                    count += int(self._emit_join(rid, rname, w, n, source="poll",
                                                 dedup_window=win))
        return count

    # 退出方式的旁证：微信 4.x 不存「X 被移出群聊」，踢人只能靠比对发现，
    # 于是「主动退群 / 被踢」在数据上无法直接区分。但可以看旁证：
    #   · 主动退群：退出前是「收尾」姿态，最后发言往往早于退出几十分钟以上
    #   · 被踢：通常是吵架/刷屏中被管理员处理，最后发言离退出只有几分钟
    # 于是记录「最后发言 → 发现退出」的间隔，作为 hint 展示，绝不写成结论。
    _ACTIVITY_GAP_QUERY = None
    _SELF_LEAVE_GAP = 3600.0        # > 1 小时视为像主动退群
    _KICK_GAP = 600.0              # < 10 分钟视为像被踢
    _SUSPECT_MAX_GAP = 1800.0      # 30 分钟内退出的才尝试推断疑似操作人

    def _record_activity_gap(self, room_id: str, wxid: Optional[str],
                             name: str) -> None:
        if not wxid or self.wx is None:
            return
        getter = getattr(self.wx, "last_message_ts", None)
        if getter is None:
            return
        try:
            last = getter(room_id, wxid)
        except Exception:
            return
        if not last:
            return
        gap = max(0.0, time.time() - float(last))
        hint = ""
        if gap < self._KICK_GAP:
            hint = f"退出前 {int(gap // 60)} 分钟还在发言，疑似被移出"
        elif gap > self._SELF_LEAVE_GAP:
            hint = f"退出前 {int(gap // 3600)} 小时无发言，更像主动退群"
        else:
            hint = f"最后发言距退出 {int(gap // 60)} 分钟，无法判断"

        # 疑似操作人：退出只可能由群主/管理员发起。若退群者最后发言之后、
        # 到本次轮询发现为止，有群主/管理员发过言，则把最近发言的那位
        # 列为「疑似操作人」（只作线索，不下结论）。
        suspect = self._guess_kick_operator(room_id, wxid, float(last), gap)
        if suspect:
            hint += suspect
        try:
            self.store.set_event_note_by(room_id, wxid, hint)
        except Exception:
            log.debug("写入退出方式旁证失败", exc_info=True)
        log.info("[%s] %s 退出方式旁证：%s", room_id, name, hint)

    def _guess_kick_operator(self, room_id: str, wxid: str,
                             last_ts: float, gap: float) -> str:
        """按「退出窗口内谁在发言」推断疑似操作人，返回追加的说明文本。"""
        if gap > self._SUSPECT_MAX_GAP or gap > self._SELF_LEAVE_GAP:
            return ""
        wx = self.wx
        if wx is None or not hasattr(wx, "room_admins") or not hasattr(wx, "senders_between"):
            return ""
        try:
            admins = wx.room_admins(room_id) or []
            if not admins:
                return ""
            now = time.time()
            senders = wx.senders_between(room_id, last_ts, now) or {}
            # 排除本账号自己：自己若踢人，客户端会直接落「你将 X 移出了群聊」，
            # 不会走到轮询 diff；而且自己的发言会把真正的管理员盖掉。
            self_id = getattr(wx, "self_wxid", "") or ""
            if not self_id and hasattr(wx, "_my_wxid"):
                try:
                    self_id = wx._my_wxid() or ""
                except Exception:
                    self_id = ""
            cands = []
            for a in admins:
                w = a.get("wxid")
                if not w or w == wxid or (self_id and w == self_id):
                    continue
                ts = senders.get(w)
                if ts:
                    cands.append((ts, a))
            if not cands:
                return ""
            cands.sort(key=lambda x: -x[0])
            _ts, a = cands[0]
            role = "群主" if a.get("role") == "owner" else "管理员"
            name = a.get("name") or a.get("wxid") or "?"
            extra = f"（另有 {len(cands) - 1} 名管理员同时段发言）" if len(cands) > 1 else ""
            return f"；疑似操作人：{name}（{role}，退出时段内仍有发言）{extra}"
        except Exception:
            log.debug("推断疑似操作人失败", exc_info=True)
            return ""

    # ---------------- 成员档案缓存（微信号 / 头像 md5） ----------------
    def _cache_profiles(self, room_id: str, members: dict[str, str]) -> None:
        """把群成员的 alias/头像 md5 写进 profiles 表，供事件列表展示。

        微信只对好友缓存这些，缺失是正常现象；失败静默。
        只查尚未缓存的 wxid —— 全量重查在 220 群时会把 CPU 打满。
        """
        if not hasattr(self.wx, "get_profiles"):
            return
        wxids = [w for w in members if w]
        if not wxids:
            return
        try:
            known = self.store.get_profiles(wxids)
            missing = [w for w in wxids if w not in known]
        except Exception:
            missing = wxids
        if not missing:
            return
        try:
            prof = self.wx.get_profiles(missing)
        except Exception:
            return
        if not prof:
            return
        try:
            self.store.upsert_profiles(list(prof.values()))
        except Exception:
            log.debug("profiles 写入失败", exc_info=True)

    # ---------------- 上报 ----------------
    def _emit_join(self, room_id: str, room_name: str, wxid: Optional[str],
                   name: str, source: str,
                   dedup_window: Optional[float] = None) -> bool:
        """补报/轮询发现的入群事件：先回查入群系统消息，能拿到就用真实时间。

        微信 4.x 会保存「X 邀请 Y 加入了群聊」，所以入群和退群不对称：
        入群的真实时间和邀请人通常都能捞回来，退群则完全拿不到
        （消息库里没有「X 退出了群聊」）。捞不到才退回检测时间语义。
        """
        notice = None
        try:
            if self.wx is not None and hasattr(self.wx, "find_join_notice"):
                notice = self.wx.find_join_notice(room_id, name)
        except Exception:
            log.debug("入群消息回查失败: %s %s", room_name, name, exc_info=True)

        if notice and notice.get("ts"):
            log.info("[%s] 入群事件回查到系统消息（%s 邀请），使用真实时间",
                     room_name, notice.get("operator") or "未知")
            return self._emit(room_id, room_name, JOIN, wxid, name,
                              operator=notice.get("operator") or None,
                              source=source, dedup_window=dedup_window,
                              ts=notice["ts"], ts_exact=True)
        return self._emit(room_id, room_name, JOIN, wxid, name, source=source,
                          dedup_window=dedup_window, ts_exact=False)

    def _emit(self, room_id: str, room_name: str, action: str,
              wxid: Optional[str], name: str, operator: Optional[str] = None,
              raw: str = "", source: str = "event", resolved: bool = False,
              ts: Optional[float] = None, msg_id: str = "",
              dedup_window: Optional[float] = None,
              ts_exact: bool = True) -> bool:
        if wxid and wxid in set(self.cfg.monitor.ignore_wxids):
            return False
        if action in EXIT_ACTIONS and not name:
            name = wxid or "未知成员"

        window = float(dedup_window if dedup_window is not None
                       else self.cfg.monitor.dedup_window)
        with self._lock:
            # 回溯补报带的是消息真实时间（远早于现在），seen_recently 的
            # 时间窗覆盖不到，必须再按「同群+同动作+同人+同秒」精确去重，
            # 否则每次重启都会把同一批老消息重记一遍。
            if ts and self.store.seen_exact(room_id, action, wxid, name,
                                            float(ts)):
                log.debug("精确去重跳过: %s %s %s", room_name, name, action)
                return False
            # extra（原文匹配）只对撤回启用：
            #   join/leave 的四个来源里，event 带系统消息原文、poll/startup
            #   不带，raw 不相等会让「同一人同一群同一动作」的去重彻底失效，
            #   结果就是同一件事被 event 和 poll 各记一条（踩过，11 组重复）。
            #   撤回必须保留：同一人 2 分钟内撤两条要各记一条，
            #   靠 msg_id 唯一索引 + 原文共同兜。
            extra = raw if action == RECALL else None
            if self.store.seen_recently(room_id, wxid, name, action, window,
                                        extra=extra):
                log.debug("去抖跳过: %s %s %s", room_name, name, action)
                return False

        ev = MemberEvent(
            ts=float(ts) if ts else time.time(),
            msg_id=msg_id or "",
            room_id=room_id, room_name=room_name,
            action=action, wxid=wxid, name=name, operator=operator,
            raw=raw, source=source, resolved=resolved,
            ts_exact=1 if ts_exact else 0,
        )
        self.store.record_event(ev)
        log.info("[%s] %s %s%s", room_name, action, name, f" ({wxid})" if wxid else "")

        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:
                log.exception("事件回调异常")

        if self._notify_enabled:
            try:
                self.notifier.send(ev)
            except Exception:
                log.exception("推送异常")
        return True

    # ---------------- UI 控制接口 ----------------
    def status(self) -> dict:
        wx = self.wx
        login = False
        try:
            login = bool(wx.is_login()) if wx else False
        except Exception:
            login = False
        return {
            "running": bool(self.started_at) and not self._stop.is_set(),
            "login": login,
            "self_wxid": getattr(wx, "self_wxid", "") if wx else "",
            "notify_enabled": self._notify_enabled,
            # 已配置的外部推送通道数（通知中心显示用；0 = 只记事件不推送）
            "notify_channels": len(getattr(self.cfg.notify, "channels", None) or []),
            "started_at": self.started_at,
            "uptime": (time.time() - self.started_at) if self.started_at else 0,
            "last_poll_at": getattr(self, "last_poll_at", 0.0),
            # 消息流状态：让用户能看到「撤回/系统消息监听」是否真的在工作
            "msg_targets": len(getattr(wx, "_msg_targets", []) or []) if wx else 0,
            "msg_stream": bool(
                getattr(wx, "_msg_thread", None) is not None
                and wx._msg_thread.is_alive()) if wx else False,
            "rooms": [
                {"room_id": rid, "room_name": name}
                for rid, name in self.rooms.items()
            ],
            "poll_interval": self.cfg.monitor.poll_interval,
            "event_driven": self.cfg.monitor.event_driven,
            "only_exit": self.cfg.monitor.only_exit,
            "recall_monitoring": bool(getattr(
                self.cfg.monitor, "recall_monitoring", False)),
            "dedup_window": self.cfg.monitor.dedup_window,
            "last_error": self.last_error,
        }

    def refresh_now(self) -> int:
        """手动触发一次全量 diff。"""
        if not self.rooms:
            return 0
        return self.poll_once()

    def set_rooms(self, rooms: dict[str, str]) -> None:
        """替换监控群（管理群弹窗保存时调用）：入库 + 重启消息监听。"""
        self.rooms = dict(rooms)
        for rid, name in rooms.items():
            self.store.upsert_room(rid, name)
        # 3.9.x 忽略该调用；4.x 重新定位消息表
        try:
            self.wx.stop_msg_stream()
            self.wx.start_msg_stream(list(rooms.keys()))
        except Exception:
            pass

    def set_notify(self, enabled: bool) -> None:
        self._notify_enabled = bool(enabled)

    def test_notify(self) -> None:
        demo = MemberEvent(
            ts=time.time(), room_id="test@chatroom", room_name="测试群",
            action=LEAVE, wxid="wxid_test", name="测试成员", source="manual",
        )
        self.notifier.send(demo)

    def members(self, room_id: str) -> dict[str, str]:
        return self.store.load_members(room_id)

    def room_owner(self, room_id: str) -> dict:
        """群主信息（补报/轮询事件的操作人参考；拿不到就返回空）。"""
        wx = self.wx
        if wx is None or not hasattr(wx, "room_owner"):
            return {"wxid": "", "name": ""}
        try:
            return wx.room_owner(room_id) or {"wxid": "", "name": ""}
        except Exception:
            return {"wxid": "", "name": ""}

    def get_room_name(self, room_id: str) -> str:
        return self.rooms.get(room_id) or self.store.get_room_name(room_id) or room_id

    # ---------------- 生命周期 ----------------
    def _block_until_stopped(self) -> None:
        def _sig(_s, _f):
            log.info("收到退出信号，正在停止…")
            self.stop()
        try:
            signal.signal(signal.SIGINT, _sig)
            signal.signal(signal.SIGTERM, _sig)
        except Exception:
            pass
        while not self._stop.wait(0.5):
            pass

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        try:
            if self.wx:
                self.wx.stop_msg_stream()
                self.wx.cleanup()
        except Exception:
            pass
        for t in self._threads:
            t.join(timeout=2)
        self.store.close()
        log.info("已停止")
