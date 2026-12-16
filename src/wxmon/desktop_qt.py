"""PySide6 桌面端 v3：QWebEngine 内嵌现有 Web 界面（自定义 scheme，无端口）。

    Qt 层：窗口壳 + 托盘（薄壳，菜单栏已移除——入口都在网页内）
    Web 层：现有 index.html / style.css / app.js 原样渲染
    通信：wxmon:// 自定义 scheme → webbridge（进程内，不监听端口）
    事件：monitor.on_event → EventPusher → page.runJavaScript('__wxEmit')
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QMenu, QSystemTrayIcon,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
from PySide6.QtCore import Qt, QUrl, QTimer

from . import webbridge
from .config import AppConfig

# ── 品牌与 Windows 任务栏归属 ───────────────────────────────
APP_DISPLAY_NAME = "群聊守护"
APP_USER_MODEL_ID = "GroupTrace.Desktop.DesktopClient.1"


def set_app_user_model_id() -> None:
    """把进程归属到独立 AppUserModelID。

    不设的话 Windows 会把任务栏图标归到 python.exe，导致：
      · 任务栏显示 Python 图标而非应用图标
      · 固定到任务栏后图标丢失 / 分组错乱
    必须在创建任何窗口前调用。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            APP_USER_MODEL_ID)
    except Exception:
        pass


def _icon_candidates(rel: str) -> list[Path]:
    cands = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cands.append(Path(sys._MEIPASS) / rel)
    cands.append(Path(__file__).resolve().parents[2] / rel)
    return cands


def app_icon() -> QIcon:
    for c in _icon_candidates("icon.ico"):
        if c.exists():
            return QIcon(str(c))
    return QIcon()


def alert_icon() -> QIcon:
    """提示版 logo（橙色角标）：新事件到达时托盘图标闪一下。

    优先用多档 ICO，托盘 16px 会挑原生尺寸；退回 PNG 时优先 16px。
    """
    for rel in ("icon-alert.ico", "assets/alert.ico"):
        for c in _icon_candidates(rel):
            if c.exists():
                ic = QIcon(str(c))
                if not ic.isNull():
                    return ic
    for rel in ("assets/png/alert-16.png", "assets/png/alert-32.png"):
        for c in _icon_candidates(rel):
            if c.exists():
                ic = QIcon(str(c))
                if not ic.isNull():
                    return ic
    return QIcon()


def static_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "web_static"
    return Path(__file__).parent / "web" / "static"


MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


def _resolve_static(path: str, static_root: Path) -> tuple[bytes, str] | None:
    """按相对路径解析静态文件；api 路径返回 None（交给 handler 的 API 分支）。"""
    name = path.lstrip("/") or "index.html"
    if name.startswith("api") or ".." in name:
        return None
    fp = static_root / name
    if not fp.is_file():
        fp = static_root / "index.html"
    if not fp.is_file():
        return None
    suffix = fp.suffix.lower()
    return fp.read_bytes(), MIME.get(suffix, "application/octet-stream")


class DebugPage(QWebEnginePage):
    """转发页面 JS console 到 stderr（诊断前端错误）。"""

    def javaScriptConsoleMessage(self, level, message, lineNumber, sourceId):
        import sys as _sys
        print(f"[console] {message} ({sourceId}:{lineNumber})",
              file=_sys.stderr, flush=True)


# QWebEngine 软件渲染下 backdrop-filter 会引发闪屏，注入覆盖样式
INJECT_CSS = """
(() => {
  if (window.__wxmonCss) return;
  window.__wxmonCss = true;
  const s = document.createElement('style');
  s.id = 'wxmon-qt-override';
  s.textContent = `
    *, *::before, *::after {
      backdrop-filter: none !important;
      -webkit-backdrop-filter: none !important;
    }
    .modal-mask, .drawer-mask, .mask { animation: none !important; }
    .item { animation: none !important; }
    /* 持续动画在 QWebEngine 软件渲染下会持续重绘、吃满 CPU —— 全部关闭 */
    .dot.ok, .sb-sse::before, .sk-line, .sk-ava, .sk-time,
    .is-busy::after, .new-pill, .to-top, .toast { animation: none !important; }
    /* 一次性过渡保留（时长压短），避免交互无反馈 */
    * { -webkit-font-smoothing: antialiased; }
  `;
  document.head.appendChild(s);
})()
"""


class MainWindow(QMainWindow):
    def __init__(self, cfg: AppConfig, store, monitor, client, demo: bool):
        super().__init__()
        self.cfg = cfg
        self.store = store
        self.monitor = monitor
        self.client = client
        self.demo = demo
        self._quitting = False           # 区分「点 × 最小化到托盘」与「真退出」

        self.setWindowTitle(APP_DISPLAY_NAME)
        self.setWindowIcon(app_icon())
        self.resize(1280, 840)

        # ---- WebView ----
        self.view = QWebEngineView(self)
        self.setCentralWidget(self.view)

        self.profile = QWebEngineProfile("wxmon-qt", self)
        # 缓存路径显式钉到 _ensure_data_dir 建好的目录（避开默认目录的权限坑）
        try:
            import os as _os
            from pathlib import Path as _P
            _base = _P(_os.environ.get("LOCALAPPDATA") or _P.home()) / "wxmon-qt"
            if (_base / "cache").is_dir():
                self.profile.setCachePath(str(_base / "cache" / "wxmon-qt"))
            if (_base / "data").is_dir():
                self.profile.setPersistentStoragePath(str(_base / "data" / "wxmon-qt"))
        except Exception:
            pass
        self.handler = webbridge.WxmonSchemeHandler(self._ctx, static_dir(), self)
        self.profile.installUrlSchemeHandler(webbridge.SCHEME, self.handler)
        self.handler.set_quit_hook(self.quit_app)   # 页面「退出」→ 整体退出（不弹托盘气泡）
        self.page = DebugPage(self.profile, self.view)
        self.view.setPage(self.page)

        # ---- 事件推送（后台线程 → 页面 JS + 托盘提示） ----
        self.pusher = webbridge.EventPusher(self.page, self, on_push=self._on_event_push)
        if monitor is not None:
            self.pusher.attach(monitor)
        self._alert_gen = 0
        self._last_bubble = 0.0

        # ---- 托盘（菜单栏已移除：功能入口都在网页里）----
        # 注意：这里只能调用一次。之前重复写了一行，
        # 导致每次启动创建两个 QSystemTrayIcon → 托盘出现两个图标。
        self._build_tray()

        # nosse=1：禁用 SSE 长连接（改用 5 秒轮询 + 事件推送），URL 参数决定
        self.view.load(QUrl("wxmon://app/index.html?nosse=1"))
        self.page.loadFinished.connect(self._on_load_finished)
        # 加载兜底：正常情况下页面应在数秒内 loadFinished。
        # 超时多半是 QtWebEngine 渲染进程没起来（沙箱/缓存问题），
        # 给用户一个可读的诊断而不是一片白。
        self._load_ok = False
        QTimer.singleShot(12000, self._check_loaded)

    def _check_loaded(self):
        if self._load_ok:
            return
        print("[wxmon] 页面 12 秒未打开，可能渲染进程启动失败（白屏原因之一：缓存目录权限/沙箱）。", flush=True)
        try:
            self.page.runJavaScript(
                "document && document.body && (document.body.innerHTML = "
                "'<div style=\"font-family:system-ui;padding:32px;color:#333\">"
                "页面加载超时，可能是渲染进程或缓存目录权限的问题。\\n\\n"
                "请删除目录后重试：%APPDATA%\\\\python\\\\QtWebEngine\\\\wxmon-qt "
                "和 %LOCALAPPDATA%\\\\python\\\\cache\\\\QtWebEngine\\\\wxmon-qt\\n\\n"
                "或确认杀毒软件未拦截 QtWebEngineProcess.exe。</div>', "
                "void 0)")
        except Exception:
            pass

    def _on_load_finished(self, ok: bool):
        """页面加载完成：注入样式覆盖（消除软件渲染下的闪屏）。"""
        self._load_ok = True
        print(f"[wxmon] 页面加载完成 ok={ok}", flush=True)
        if ok:
            self.page.runJavaScript(INJECT_CSS)

    # ---------------- 托盘提示（提示版 logo + 气泡） ----------------
    # 新事件到达时：托盘图标闪「提示版」（橙色角标）+ 弹系统通知气泡。
    # 气泡做节流：群多时事件密集，不节流会刷屏到无法使用。
    NOTIFY_ACTIONS = ("leave", "kick", "self_leave", "join", "recall")
    NOTIFY_THROTTLE_MS = 2500      # 全局最小间隔

    def _on_event_push(self, ev: dict):
        action = (ev or {}).get("action")
        if action not in self.NOTIFY_ACTIONS:
            return
        if self._quitting:
            return

        # 图标闪提示版
        self._alert_gen += 1
        gen = self._alert_gen
        try:
            self.tray.setIcon(alert_icon())
        except Exception:
            pass
        QTimer.singleShot(4000, lambda: self._restore_tray(gen))

        # 系统气泡（节流）
        now = time.monotonic()
        if now - getattr(self, "_last_bubble", 0.0) < self.NOTIFY_THROTTLE_MS / 1000:
            return
        self._last_bubble = now
        self._show_bubble(ev)

    def _show_bubble(self, ev: dict) -> None:
        """托盘系统通知：群名 + 成员 + 动作。"""
        labels = {
            "leave": "退群", "kick": "被移出", "join": "入群",
            "recall": "撤回消息", "self_leave": "本账号被退群",
        }
        action = ev.get("action") or ""
        title = f"{labels.get(action, action)} · {ev.get('room_name') or ''}"
        name = ev.get("name") or "未知成员"
        body = name
        if action == "recall" and ev.get("raw"):
            body = f"{name}：{str(ev['raw'])[:80]}"
        elif ev.get("operator") and ev["operator"] not in ("你", name):
            body = f"{name}（操作人 {ev['operator']}）"
        try:
            self.tray.showMessage(title, body, alert_icon(), 6000)
        except Exception:
            try:
                self.tray.showMessage(title, body)
            except Exception:
                pass

    def _restore_tray(self, gen: int):
        if gen != self._alert_gen or self._quitting:
            return
        try:
            self.tray.setIcon(self.windowIcon())
        except Exception:
            pass

    # ---------------- 上下文 ----------------
    def _ctx(self) -> dict:
        return {"cfg": self.cfg, "store": self.store,
                "monitor": self.monitor, "client": self.client,
                "demo": self.demo}

    # ---------------- 托盘 ----------------
    def _build_tray(self):
        # 幂等：重复调用会多出一个托盘图标，这里直接返回
        if getattr(self, "tray", None) is not None:
            print("[tray] 已存在，跳过重复创建", flush=True)
            return
        print("[tray] 创建托盘图标", flush=True)
        self.tray = QSystemTrayIcon(self)
        icon = self.windowIcon()
        if icon.isNull():
            from PySide6.QtWidgets import QStyle
            icon = self.style().standardIcon(QStyle.SP_ComputerIcon)
        self.tray.setIcon(icon)
        self.tray.setToolTip(APP_DISPLAY_NAME)

        menu = QMenu()
        act_show = QAction("显示主窗口", self)
        act_show.triggered.connect(self.show_normal)
        menu.addAction(act_show)
        menu.addSeparator()

        # 开机自启（托盘直接可切，和设置页同一个开关/同一个注册表项）
        self.act_autostart = QAction("开机自启：关", self, checkable=True, checked=False)
        self.act_autostart.toggled.connect(self._on_tray_autostart)
        menu.addAction(self.act_autostart)

        self.act_notify = QAction("外部告警：开", self, checkable=True, checked=True)
        self.act_notify.toggled.connect(self.js_toggle_notify)
        menu.addAction(self.act_notify)
        menu.addSeparator()
        act_quit = QAction("退出", self)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)

        self._refresh_tray_autostart()


        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

    def _refresh_tray_autostart(self):
        """按注册表实际状态刷新托盘里的勾选（不信 yaml）。"""
        try:
            from .autostart import get_autostart
            on = get_autostart()
        except Exception:
            on = False
        if getattr(self, "act_autostart", None) is not None:
            self.act_autostart.blockSignals(True)
            self.act_autostart.setChecked(on)
            self.act_autostart.setText("开机自启：" + ("开" if on else "关"))
            self.act_autostart.blockSignals(False)

    def _on_tray_autostart(self, checked):
        from .autostart import set_autostart
        ok, msg = set_autostart(bool(checked))
        if ok:
            try:
                cfg = getattr(self, "cfg", None)
                if cfg is not None:
                    cfg.prefs.autostart = bool(checked)
                    from .config import save_config_file
                    save_config_file(cfg)
            except Exception:
                pass
        else:
            self.tray.showMessage(APP_DISPLAY_NAME, msg,
                                  QSystemTrayIcon.Warning, 4000)
        # 以注册表实际状态为准刷新（设置页里改完后也会重新读到）
        self._refresh_tray_autostart()

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self.show_normal()

    def show_normal(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self._quitting:
            # 真·退出（页面「退出」/菜单/托盘）：正常关闭窗口，不弹托盘气泡
            event.accept()
            return
        event.ignore()
        self.hide()
        self.tray.showMessage(APP_DISPLAY_NAME, "程序在托盘运行，右键托盘可退出",
                              QSystemTrayIcon.Information, 2000)

    def quit_app(self):
        if self._quitting:
            return
        self._quitting = True
        if self.monitor is not None:
            try:
                self.monitor.stop()
            except Exception:
                pass
        try:
            self.tray.hide()                 # 先摘托盘，避免退出瞬间残留图标/气泡
        except Exception:
            pass
        QApplication.quit()

    # ---------------- JS 桥 ----------------
    def js_refresh(self):
        """供托盘/内部触发的刷新（菜单栏已移除，保留给托盘菜单用）。"""
        if self.monitor is not None:
            self.page.runJavaScript("document.getElementById('btnRefresh').click()")

    def js_toggle_notify(self, on: bool):
        self.act_notify.setText("外部告警：开" if on else "外部告警：关")
        self.page.runJavaScript(
            f"if (window.state && state.notifyEnabled != ({'true' if on else 'false'})) "
            f"document.getElementById('btnNotify').click()")


# ---------------- 单实例 ----------------

SINGLE_INSTANCE_KEY = "GroupTrace.Desktop.SingleInstance.v1"
_MUTEX_NAME = "Global\\GroupTrace.Desktop.SingleInstance.v1"
_mutex_handle = None          # 必须持有引用：句柄被回收就等于释放了实例锁


def _acquire_named_mutex() -> bool:
    """Windows 命名 Mutex 判定是否已有实例。

    比 QLocalSocket 连接探测可靠：内核对象，进程异常退出也会自动释放，
    不会因为连接超时误判而开出第二个实例。
    """
    global _mutex_handle
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        h = k32.CreateMutexW(None, wintypes.BOOL(True), _MUTEX_NAME)
        if not h:
            return True                      # 拿不到句柄就不阻止启动
        if k32.GetLastError() == 183:        # ERROR_ALREADY_EXISTS
            k32.CloseHandle(h)
            return False
        _mutex_handle = h
        return True
    except Exception:
        return True


class SingleInstance:
    """保证只跑一个桌面实例。

    两层判定：
      1. Windows 命名 Mutex —— 权威判定（内核对象，进程崩了会自动释放）
      2. QLocalSocket      —— 仅用于把已有窗口提到前台，失败也不影响判定
    """

    def __init__(self):
        self._server = None
        self._on_activate = None

    def set_activate_handler(self, fn) -> None:
        """窗口创建后再绑定「前置窗口」回调。"""
        self._on_activate = fn

    def acquire(self) -> bool:
        """True = 我是第一个实例；False = 已有实例。"""
        first = _acquire_named_mutex()
        if not first:
            self._notify_existing()
            return False

        # 我是第一个 → 起本地服务，等后来的实例来敲窗口
        from PySide6.QtNetwork import QLocalServer
        try:
            QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
        except Exception:
            pass
        self._server = QLocalServer()
        try:
            self._server.newConnection.connect(self._on_new_conn)
            if not self._server.listen(SINGLE_INSTANCE_KEY):
                print(f"[single] 本地服务监听失败（不影响单实例）："
                      f"{self._server.errorString()}", flush=True)
        except Exception:
            pass
        return True

    def _notify_existing(self) -> None:
        """通知已在跑的实例把窗口提到前台。"""
        from PySide6.QtNetwork import QLocalSocket
        try:
            sock = QLocalSocket()
            sock.connectToServer(SINGLE_INSTANCE_KEY)
            if sock.waitForConnected(1200):
                sock.write(b"show\n")
                sock.flush()
                sock.waitForBytesWritten(600)
                sock.disconnectFromServer()
        except Exception:
            pass

    def _on_new_conn(self) -> None:
        if self._server is None:
            return
        conn = self._server.nextPendingConnection()
        if conn is None:
            return

        def _read():
            try:
                data = bytes(conn.readAll())
                if b"show" in data and self._on_activate is not None:
                    self._on_activate()
            except Exception:
                pass

        try:
            conn.readyRead.connect(_read)
            conn.disconnected.connect(conn.deleteLater)
        except Exception:
            pass


# ---------------- 入口 ----------------

def _patch_qtwebengine():
    """让 QWebEngine 在受限环境下也能起来（白屏修复）。

   症状：窗口能开、监控线程正常，但页面全白；stderr 里反复出现
     `Unable to move the cache: 拒绝访问 (0x5)` / `Gpu Cache Creation failed`
     —— 渲染进程起不来，WebView 只剩空白。

   三个措施（都在 QApplication 之前设置，Chromium 启动时只读一次）：
     1. 关 Chromium 沙箱：本应用是本地监控桌面端，不靠浏览器沙箱隔离，
        而在受限令牌/杀软拦截下沙箱会让渲染子进程直接起不来；
     2. 关 GPU / 着色器磁盘缓存：软件渲染足够，且能绕开缓存目录被占用；
     3. 兜底给一个明确可写的用户数据目录（见 _ensure_data_dir）。
    """
    import os

    os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    for f in ("--no-sandbox", "--disable-gpu", "--disable-gpu-shader-disk-cache",
              "--disable-software-rasterizer", "--disable-dev-shm-usage"):
        if f not in flags:
            flags = (flags + " " + f).strip()
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags


def _ensure_data_dir() -> None:
    """把 QWebEngine 的缓存/用户数据指到确定可写的位置。

    默认位置是 %APPDATA%\\python\\QtWebEngine\\<name>，由进程身份决定；
    受限令牌或杀软可能让它变成「拒绝访问」，然后就是白屏。
    这里显式创建并写入自己的目录，权限随应用目录走。
    """
    import os
    from pathlib import Path

    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "wxmon-qt"
    for sub in ("cache", "data"):
        try:
            (base / sub).mkdir(parents=True, exist_ok=True)
        except Exception:
            return
    os.environ.setdefault("QTWEBENGINE_CACHE_PATH", str(base / "cache"))
    os.environ.setdefault("QTWEBENGINE_DATA_PATH", str(base / "data"))


def run_qt(cfg: AppConfig, demo: bool = False) -> int:
    _patch_qtwebengine()
    _ensure_data_dir()
    # AppUserModelID 必须在建窗前设置（任务栏图标归属）
    set_app_user_model_id()
    # scheme 必须在 QApplication 之前注册
    webbridge.register_scheme()

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_DISPLAY_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setOrganizationName("GroupTrace")
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)

    # ── 单实例检查（必须在连微信库 / 建监控线程之前）──
    guard = SingleInstance()
    if not guard.acquire():
        # 已有实例在跑，已通知它前置窗口，本进程直接退出
        print(f"{APP_DISPLAY_NAME} 已在运行，已切换到已有窗口。", flush=True)
        return 0

    # 配置里开了开机自启、但注册表项被手动删掉时补齐（只保证“开”的一致）
    try:
        from .autostart import repair_autostart_if_enabled
        repair_autostart_if_enabled(cfg)
    except Exception:
        pass

    store = None
    monitor = None
    client = None

    if not demo:
        from .wxclient_factory import create_wx_client
        from .monitor import Monitor

        client = create_wx_client(cfg.wcf)
        try:
            client.connect()
        except Exception as e:
            print(f"连接微信失败: {e}")
            client = None
        if client is not None:
            monitor = Monitor(cfg, client)
            monitor.start(block=False)
            store = monitor.store

    win = MainWindow(cfg, store, monitor, client, demo)
    # 第二个实例发来「show」时，把本窗口提到前台
    guard.set_activate_handler(win.show_normal)
    win.show()

    # 预热慢接口（wx_profile 读 PE ≈200ms、list_rooms ≈550ms）：
    # 首屏渲染期间后台填缓存，用户点开群管理/状态面板时直接命中
    def _warm() -> None:
        try:
            from .wxclient_v4 import wx_profile as _wp
            _wp()
        except Exception:
            pass
        try:
            if client is not None:
                client.list_rooms()
        except Exception:
            pass
        try:
            if store is not None:
                store.room_summaries()
        except Exception:
            pass
        # 预取事件涉及者的头像（本地 head_image 只覆盖约 7%，
        # 但 contact.big_head_url 约 97% 有值且 CDN 可直连）
        try:
            if client is not None and store is not None:
                wxids = [r[0] for r in store._conn.execute(  # noqa: SLF001
                    "SELECT DISTINCT wxid FROM events "
                    "WHERE wxid IS NOT NULL AND wxid != '' LIMIT 300").fetchall()]
                n = webbridge.prefetch_avatars(wxids, client)
                if n:
                    print(f"头像预取入队 {n} 个", flush=True)
        except Exception:
            pass
    import threading as _th
    _th.Thread(target=_warm, name="warmup", daemon=True).start()

    code = app.exec()

    # 退出兜底：/api/shutdown 路径里 monitor.stop() 可能已执行过，
    # 这里全部幂等化（重复 stop/cleanup/close 不应抛错阻断退出）。
    if monitor is not None:
        try:
            monitor.stop()
        except Exception:
            pass
    if client is not None:
        try:
            client.cleanup()
        except Exception:
            pass
    if store is not None:
        try:
            store.close()
        except Exception:
            pass
    return code