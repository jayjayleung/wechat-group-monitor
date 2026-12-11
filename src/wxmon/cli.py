"""命令行入口：python -m wxmon <command>"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

from .config import load_config
from .models import LEAVE, MemberEvent
from .notifier import Notifier, format_text
from .parser import parse_system_message, normalize

DEFAULT_CONFIG = "config/config.yaml"

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)-12s %(message)s"


def _stdout_usable() -> bool:
    """打包/无控制台环境下 sys.stdout 可能是 None 或 GBK 只写流，不能给 logging 用。"""
    if sys.stdout is None:
        return False
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    if enc in ("gbk", "cp936", "mbcs"):
        return False  # 群名里的 emoji 会直接炸掉 StreamHandler
    return True


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    # 打包 exe / pythonw：没有可用控制台，只用文件日志（desktop._setup_logging）
    if not _stdout_usable():
        logging.basicConfig(level=level, handlers=[])
    else:
        logging.basicConfig(
            level=level,
            format=LOG_FORMAT,
            datefmt="%H:%M:%S",
            stream=sys.stdout,
        )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _cfg(path: str):
    """加载配置；不存在时自动写一份默认配置（打包 exe 首启 / 开发机都适用）。"""
    p = Path(path)
    if not p.is_absolute():
        if getattr(sys, "frozen", False):
            p = Path(sys.executable).parent / path
        else:
            p = Path(__file__).resolve().parents[2] / path
    if not p.exists():
        # 优先从 example 复制（仓库里有的话），否则生成默认
        example = p.parent / "config.example.yaml"
        if example.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy(example, p)
        else:
            from .config import write_default_config
            write_default_config(p)
        print(f"已生成默认配置: {p}")
    return load_config(p)


# ---------------- run ----------------
def cmd_run(args) -> int:
    from .monitor import Monitor

    cfg = _cfg(args.config)
    mon = Monitor(cfg)
    try:
        mon.start()
    except KeyboardInterrupt:
        pass
    finally:
        mon.stop()
    return 0


# ---------------- rooms ----------------
def cmd_rooms(args) -> int:
    from .wxclient import WxClient

    cfg = _cfg(args.config)
    wx = WxClient(cfg.wcf)
    wx.connect()
    if not wx.is_login():
        print("微信未登录")
        return 2
    rooms = wx.list_rooms()
    if not rooms:
        print("没有读到群，确认微信已登录且 wcf 正常")
        return 1
    print(f"共 {len(rooms)} 个群：\n")
    print(f"{'群名称':<30} roomid")
    print("-" * 80)
    for rid, name in sorted(rooms.items(), key=lambda kv: kv[1]):
        print(f"{name[:28]:<30} {rid}")
    print("\n把 roomid 或群名称填到 config/monitor.rooms 即可。")
    wx.cleanup()
    return 0


# ---------------- members ----------------
def cmd_members(args) -> int:
    from .wxclient import WxClient

    cfg = _cfg(args.config)
    wx = WxClient(cfg.wcf)
    wx.connect()
    rooms = wx.match_rooms([args.room] if args.room else cfg.monitor.rooms)
    if not rooms:
        print("没有匹配到群")
        return 1
    for rid, name in rooms.items():
        members = wx.get_members(rid)
        print(f"\n== {name} ({rid}) 共 {len(members)} 人 ==")
        for wxid, nick in members.items():
            print(f"  {wxid:<32} {nick}")
    wx.cleanup()
    return 0


# ---------------- parse ----------------
def cmd_parse(args) -> int:
    text = " ".join(args.text) if args.text else sys.stdin.read()
    ev = parse_system_message(text)
    if ev is None:
        print(json.dumps({"matched": False, "input": normalize(text)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps({"matched": True, **ev.__dict__}, ensure_ascii=False, indent=2))
    return 0


# ---------------- simulate ----------------
SAMPLES = [
    '"张三"退出了群聊',
    '“李四”退出了群聊',
    '"王五"\u2005退出了群聊',
    '你将"赵六"移出了群聊',
    '"群主"将"钱七"移出了群聊',
    '你被"孙八"移出了群聊',
    '你退出了群聊',
    '"周九"邀请"吴十"加入了群聊',
    '"郑十一"通过扫描"你"分享的二维码加入群聊',
    '"王五"修改群名为"测试群"',
]


def cmd_simulate(args) -> int:
    cfg = _cfg(args.config)
    notifier = Notifier(cfg.notify)
    print("=== 解析器自检 ===")
    ok = 0
    for s in SAMPLES:
        ev = parse_system_message(s)
        if ev:
            ok += 1
            print(f"  ✅ {normalize(s):<40} -> {ev.action:<10} name={ev.name!r} op={ev.operator!r}")
        else:
            print(f"  ⬜ {normalize(s):<40} -> 非成员变动")
    print(f"\n{ok}/{len(SAMPLES)} 条解析成功\n")

    if args.notify:
        print("=== 推送测试通知 ===")
        demo = MemberEvent(
            ts=time.time(), room_id="12345678@chatroom", room_name="测试群",
            action=LEAVE, wxid="wxid_demo000000", name="张三", source="event",
        )
        print(format_text(demo))
        notifier.send(demo)
        print("\n推送完成")
    return 0


# ---------------- app ----------------
def cmd_app(args) -> int:
    cfg = _cfg(args.config)
    # 主路径：PySide6 纯控件（无端口、无 WebView）
    if not args.native and not args.browser:
        try:
            from .desktop_qt import run_qt
            return run_qt(cfg, demo=args.demo)
        except ImportError as e:
            print(f"PySide6 不可用：{e}")
            print("请先安装桌面依赖：pip install 'PySide6>=6.6'")
            print("或改用浏览器模式：wxmon ui")
            return 2


# ---------------- ui ----------------
def cmd_ui(args) -> int:
    from .web import serve

    cfg = _cfg(args.config)
    serve(cfg, host=args.host, port=args.port, demo=args.demo,
          open_browser=args.open)
    return 0


# ---------------- history ----------------
def cmd_history(args) -> int:
    from .storage import Store

    cfg = _cfg(args.config)
    store = Store(cfg.db_path)
    rows = store.recent_events(args.limit)
    if not rows:
        print("暂无事件记录")
        return 0
    print(f"{'时间':<20} {'群':<16} {'动作':<10} {'成员':<16} wxid")
    print("-" * 100)
    for r in rows:
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"]))
        print(f"{ts:<20} {(r['room_name'] or '')[:14]:<16} {r['action']:<10} "
              f"{(r['name'] or '')[:14]:<16} {r['wxid'] or '-'}")
    store.close()
    return 0


# ---------------- main ----------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wxmon", description="微信群成员变动监控")
    p.add_argument("-c", "--config", default=DEFAULT_CONFIG, help="配置文件路径")
    p.add_argument("-v", "--verbose", action="store_true", help="调试日志")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("run", help="启动监控（命令行）").set_defaults(func=cmd_run)

    u = sub.add_parser("ui", help="启动 Web 控制台（浏览器打开）")
    u.add_argument("--host", default="127.0.0.1", help="监听地址")
    u.add_argument("--port", type=int, default=8787, help="端口")
    u.add_argument("--demo", action="store_true", help="演示模式：假数据，无需微信")
    u.add_argument("--open", action="store_true", help="自动打开浏览器")
    u.set_defaults(func=cmd_ui)

    app = sub.add_parser("app", help="启动桌面应用（带系统托盘）")
    app.add_argument("--host", default="127.0.0.1", help="监听地址")
    app.add_argument("--port", type=int, default=8787, help="端口")
    app.add_argument("--demo", action="store_true", help="演示模式：假数据，无需微信")
    app.add_argument("--minimized", action="store_true", help="启动时最小化到托盘")
    app.add_argument("--no-browser", action="store_true", help="端口占用时不要唤起浏览器")
    app.add_argument("--native", action="store_true",
                     help="强制 PySide6 原生窗口（默认行为，保留兼容）")
    app.add_argument("--browser", action="store_true",
                     help="回退旧浏览器模式（起本地端口）")
    app.set_defaults(func=cmd_app)

    r = sub.add_parser("rooms", help="列出所有群及其 roomid")
    r.set_defaults(func=cmd_rooms)

    m = sub.add_parser("members", help="打印群成员列表")
    m.add_argument("room", nargs="?", help="群 roomid 或群名，省略则用配置里的群")
    m.set_defaults(func=cmd_members)

    s = sub.add_parser("parse", help="解析一条系统消息文本")
    s.add_argument("text", nargs="*", help="消息内容")
    s.set_defaults(func=cmd_parse)

    sim = sub.add_parser("simulate", help="离线自检（不需要微信）")
    sim.add_argument("--notify", action="store_true", help="同时推送一条测试通知")
    sim.set_defaults(func=cmd_simulate)

    h = sub.add_parser("history", help="查看最近事件")
    h.add_argument("--limit", type=int, default=50)
    h.set_defaults(func=cmd_history)
    return p


def main(argv: list[str] | None = None) -> int:
    # pythonw（双击 .pyw / 快捷方式）没有控制台：sys.stdout/stderr 为 None，
    # print() 会直接抛 AttributeError。用丢弃式缓冲替代，日志走文件。
    if sys.stdout is None or sys.stderr is None:
        import io

        if sys.stdout is None:
            sys.stdout = io.StringIO()  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = io.StringIO()  # type: ignore[assignment]

    # 中文输出在非 UTF-8 控制台会崩：Windows 默认 cp936/cp1252，
    # 重定向到文件时同样如此（报 charmap codec can't encode）。
    # 统一在入口修正编码，errors='replace' 保证极端情况也不会中断。
    for _stream in (sys.stdout, sys.stderr):
        _reconf = getattr(_stream, "reconfigure", None)
        if _reconf is not None:
            try:
                _reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass

    # 双击 exe（无任何参数）时默认启动桌面端，而不是 argparse 报错退出
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        argv = ["app"]
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        logging.getLogger("wxmon").error("%s", e)
        if args.verbose:
            logging.exception("详细堆栈")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
