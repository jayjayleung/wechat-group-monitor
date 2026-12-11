# -*- mode: python ; coding: utf-8 -*-
# wxmon-qt：PySide6 + QWebEngine 桌面端打包（onedir）。
#
# 关键：
#   1. QWebEngine：用 PySide6_add_qt5_dlls / 完整 hooks（PyInstaller 6+ 已内置）
#   2. 自定义 wxmon:// scheme 需要 FetchApiAllowed 标志（Qt 6.12）
#   3. web/static 打进 _MEIPASS/web_static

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
        'wxmon.notify',
        'wxmon.notifier',
        'wxmon.monitor',
        'wxmon.storage',
        'wxmon.parser',
        'wxmon.models',
        'wxmon.config',
        'wxmon.wxclient',
        'wxmon.wxclient_v4',
        'wxmon.wxclient_factory',
        'wxmon.demo',
        'wxmon.desktop',
        'wxmon.notifier',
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