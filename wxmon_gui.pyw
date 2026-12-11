"""双击启动 wxmon 桌面端（.pyw 关联 pythonw，无控制台窗口）。

用法：双击本文件，或在桌面创建指向本文件的快捷方式。
"""
import os
import sys

# 让 .pyw 双击也能找到 src 下的 wxmon 包（无需 pip install）
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from wxmon.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["app"]))