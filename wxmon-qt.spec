# -*- mode: python ; coding: utf-8 -*-
# wxmon-qt：PySide6 + QWebEngine 桌面端打包（onedir）。
#
# 关键：
#   1. QWebEngine：PyInstaller 6+ 内置 hooks 会带齐 Qt 依赖
#   2. 自定义 wxmon:// scheme 需要 FetchApiAllowed 标志（Qt 6.12）
#   3. web/static 打进 _MEIPASS/web_static
#   4. 末尾按白名单裁掉用不到的 Qt 资源（实测可省 ~130 MB）

import os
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

pyz = PYZ(a.pure, a.zipped_data)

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

# ─────────────────────────── 体积裁剪 ───────────────────────────
# 逐项实测过（删掉 → 启动 → 观察进程存活）：
#   可删：DevTools 资源(83MB)、软件 OpenGL 回退(19.7MB)、QML 模块目录(18.6MB)
#   必需：Qt6Quick / Qt6Qml / Qt6QmlModels —— QtWebEngine 的 JS 引擎依赖它们，
#         删了应用直接起不来（试过）
# 翻译文件只留中英，其余 200 多个语言包没有意义。
import shutil
from pathlib import Path

_dist = Path(DISTPATH) / 'wxmon-qt'
_internal = _dist / '_internal'

_DROP_FILES = [
    '_internal/PySide6/resources/qtwebengine_devtools_resources.debug.pak',
    '_internal/PySide6/resources/qtwebengine_devtools_resources.pak',
    '_internal/PySide6/opengl32sw.dll',
]
_DROP_DIRS = [
    '_internal/PySide6/qml',
]

_freed = 0.0
for _rel in _DROP_FILES:
    _p = _dist / _rel
    if _p.is_file():
        _freed += _p.stat().st_size / 1024 / 1024
        _p.unlink()
for _rel in _DROP_DIRS:
    _p = _dist / _rel
    if _p.is_dir():
        _freed += sum(f.stat().st_size for f in _p.rglob('*') if f.is_file()) / 1024 / 1024
        shutil.rmtree(_p)

_tr = _internal / 'PySide6' / 'translations'
if _tr.is_dir():
    for _f in list(_tr.glob('*.qm')):
        if not any(k in _f.name for k in ('zh_CN', 'zh_TW', 'en')):
            _freed += _f.stat().st_size / 1024 / 1024
            _f.unlink()

_total = sum(f.stat().st_size for f in _dist.rglob('*') if f.is_file()) / 1024 / 1024
# 只用 ASCII：CI 的 stdout 是 cp1252，print 中文会抛 UnicodeEncodeError
# 直接把打包流程干掉（踩过一次）。
print(f"[spec] trimmed {_freed:.1f} MB -> bundle {_total:.1f} MB")
