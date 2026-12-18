# -*- mode: python ; coding: utf-8 -*-
# wxmon-qt：PySide6 + QWebEngine 桌面端打包（onefile 单 exe）。
#
# 关键：
#   1. QWebEngine：PyInstaller 6+ 内置 hooks 会带齐 Qt 依赖
#   2. 自定义 wxmon:// scheme 需要 FetchApiAllowed 标志（Qt 6.12）
#   3. web/static 打进 _MEIPASS/web_static（onefile 会在 _MEIPASS 里）
#   4. 末尾按白名单裁掉用不到的 Qt 资源（实测可省 ~130 MB）
#   5. onefile 模式下裁剪要发生在 EXE 构建之前（改 a.binaries/a.datas 两个列表），
#      不能再事后去 dist 目录里删 —— 因为 dist 里只会有一个 wxmon-qt.exe。

import os
import re
import shutil
import sys

sys_path = os.path.join(SPECPATH, 'src')

a = Analysis(
    ['src/wxmon/__main__.py'],
    pathex=[sys_path],
    binaries=[],
    datas=[
        ('icon.ico', '.'),
        ('icon-alert.ico', '.'),
        ('src/wxmon/web/static', 'web_static'),
        ('assets/png/icon-64.png', 'assets/png'),
        ('assets/png/alert-16.png', 'assets/png'),
        ('assets/png/alert-32.png', 'assets/png'),
        ('assets/png/alert-128.png', 'assets/png'),
        ('assets/alert.ico', 'assets'),
    ],
    hiddenimports=[
        # 包内模块（PyInstaller 静态分析可能漏相对导入）
        'wxmon.desktop_qt',
        'wxmon.webbridge',
        'wxmon.notifier',
        'wxmon.monitor',
        'wxmon.storage',
        'wxmon.parser',
        'wxmon.msgdesc',
        'wxmon.models',
        'wxmon.config',
        'wxmon.wxclient',
        'wxmon.wxclient_v4',
        'wxmon.wxclient_factory',
        'wxmon.demo',
        'wxmon.autostart',
        # Qt / QtWebEngine
        'PySide6.QtSvg',
        'PySide6.QtWebEngineCore',
        'PySide6.QtWebEngineWidgets',
        'PySide6.QtWebSockets',
        'PySide6.QtNetwork',
        'PySide6.QtPrintSupport',
        'PySide6.QtPdf',
        'PySide6.QtPdfWidgets',
        'shiboken6',
        # SQLite + 加密 + 压缩
        'sqlcipher3',
        'zstandard',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'pytest', 'tests'],
    noarchive=False,
)

# ─────────────────────────── 体积裁剪 ───────────────────────────
# 逐项实测过（删掉 → 启动 → 观察进程存活）：
#   可删：DevTools 资源(83MB)、软件 OpenGL 回退(19.7MB)、QML 模块目录(18.6MB)
#   必需：Qt6Quick / Qt6Qml / Qt6QmlModels —— QtWebEngine 的 JS 引擎依赖它们，
#         删了应用直接起不来（试过）
# 翻译文件只留中英，其余 200 多个语言包没有意义。
#
# onefile 模式下裁剪要在 EXE 构建前做：从 a.binaries / a.datas 两个 TOC 列表里
# 把不需要的条目过滤掉，再交给 EXE。
_freed = 0.0

def _should_drop_bin(name):
    """a.binaries 条目：PyInstaller 6+ 是 5-tuple（name, path, ...）。

    注意：Windows 上 TOC 里的路径是反斜杠（PySide6\\qml\\...），
    统一转成正斜杠再比对，否则一条都匹配不上（实测目录版会胖 130MB）。
    """
    n = name.replace("\\", "/")
    for bad in ("PySide6/resources/qtwebengine_devtools_resources.debug.pak",
                "PySide6/resources/qtwebengine_devtools_resources.pak",
                "PySide6/opengl32sw.dll"):
        if n.endswith(bad):
            return True
    if n.startswith("PySide6/qml/"):
        return True
    if n.endswith(".qm") and not any(k in n for k in ("zh_CN", "zh_TW", "en")):
        return True
    return False

def _should_drop_data(name):
    return _should_drop_bin(name)

_orig_bin = list(a.binaries)
a.binaries = [x for x in a.binaries if not _should_drop_bin(x[0])]
_orig_dat = list(a.datas)
a.datas = [x for x in a.datas if not _should_drop_data(x[0])]
_freed += sum(len(str(x)) for x in _orig_bin) // 1024  # 粗略统计条目数
_freed += sum(len(str(x)) for x in _orig_dat) // 1024

pyz = PYZ(a.pure, a.zipped_data)

# 两种产物：
#   默认 onedir —— 启动快（实测 ~2s）。目录版首次解压一次即可，后续启动不再解包。
#   WXMON_ONEFILE=1 —— 单文件 exe，便携，但每次启动都要把 ~225MB 自解压到 %TEMP%，
#   实测稳定 12~13 秒（杀软逐文件扫描），只适合偶尔运行/拷给别人。
_ONEFILE = os.environ.get("WXMON_ONEFILE") == "1"

if _ONEFILE:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        exclude_binaries=False,
        name='wxmon-qt',
        debug=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        icon='icon.ico',
        version='version_info.txt',
    )
    import os as _os
    _exe = _os.path.join(DISTPATH, "wxmon-qt.exe")
    if _os.path.exists(_exe):
        print(f"[spec] onefile {_exe}: {_os.path.getsize(_exe) / 1024 / 1024:.1f} MB")
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name='wxmon-qt',
        debug=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        icon='icon.ico',
        version='version_info.txt',
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name='wxmon-qt',
    )
    import os as _os
    _dir = _os.path.join(DISTPATH, "wxmon-qt")
    if _os.path.isdir(_dir):
        _total = 0
        for _root, _dirs, _files in _os.walk(_dir):
            for _f in _files:
                try:
                    _total += _os.path.getsize(_os.path.join(_root, _f))
                except OSError:
                    pass
        print(f"[spec] onedir {_dir}: {_total / 1024 / 1024:.1f} MB")
