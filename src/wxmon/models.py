"""数据模型。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, asdict
from typing import Optional


# 事件类型
LEAVE = "leave"          # 主动退群
KICK = "kick"            # 被管理员/群主移出
SELF_LEAVE = "self_leave"  # 机器人账号自己退出了群
JOIN = "join"            # 有人进群
RECALL = "recall"        # 撤回消息（raw 字段带原文，可能取不到）
UNKNOWN = "unknown"


@dataclass
class SystemEvent:
    """从 10000/10002 系统消息解析出的一条群成员变动。"""
    action: str
    name: str                       # 系统消息里的显示名（群昵称 / 昵称）
    operator: Optional[str] = None  # 操作者显示名（踢人时）
    raw: str = ""
    ts: float = field(default_factory=time.time)

    @property
    def is_exit(self) -> bool:
        return self.action in (LEAVE, KICK, SELF_LEAVE)


@dataclass
class MemberEvent:
    """对外上报的一条成员变动（已尽量绑定 wxid）。"""
    ts: float
    room_id: str
    room_name: str
    action: str
    wxid: Optional[str]
    name: str
    operator: Optional[str] = None
    raw: str = ""
    source: str = "event"      # event = 系统消息触发, poll = 轮询 diff 兜底
    resolved: bool = False     # 是否已和真实成员列表对上号
    # 来源消息的唯一标识（server_id 或 <table>:<local_id>）。
    # 用于跨重启去重：回溯补报会反复读到同一批老消息，
    # 只靠时间窗口去抖（dedup_window）拦不住。
    msg_id: str = ""
    # 时间精度：1 = 真实发生时间（来自系统消息的 create_time），
    #           0 = 检测时间（成员列表比对发现的时刻，真实时间不可知）。
    #
    # 为什么要区分：微信 4.x 的消息库里根本没有「X 退出了群聊」系统消息
    # （实测 88958 条系统消息里，退群类只有「你被…移出群聊」这种自己的），
    # 所以退群只能靠成员列表 diff 发现 —— 那时只知道「现在发现少了一个人」，
    # 不知道他是十分钟前还是一小时前走的。启动补报/轮询两个来源都这样，
    # 同一批 diff 出来的事件还会共享同一个时间戳，看起来像「同时退群」。
    ts_exact: int = 1

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RoomState:
    """某个群的成员快照。"""
    room_id: str
    room_name: str
    members: dict[str, str] = field(default_factory=dict)   # wxid -> 显示名
    updated_at: float = field(default_factory=time.time)

    def diff(self, new_members: dict[str, str]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """返回 (离开的人, 进来的人)，元素为 (wxid, name)。"""
        old = self.members
        gone = [(w, old[w]) for w in old if w not in new_members]
        came = [(w, new_members[w]) for w in new_members if w not in old]
        return gone, came
