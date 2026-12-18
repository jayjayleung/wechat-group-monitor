"""从 CHANGELOG.md 提取指定版本的更新内容，生成 Release 说明。

用法: python scripts/release_notes.py <version> [output_path]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def section(text: str, version: str) -> str:
    """取 `## vX.Y.Z` 到下一个 `## ` 之间的内容。"""
    out: list[str] = []
    capture = False
    pat = re.compile(rf"^##\s+\[?v?{re.escape(version)}\]?\b")
    for line in text.splitlines():
        if line.startswith("## "):
            if capture:
                break
            if pat.match(line):
                capture = True
                continue
        if capture:
            out.append(line)
    return "\n".join(out).strip()


def build(version: str, changelog: str) -> str:
    body = section(changelog, version) or "_（该版本未在 CHANGELOG.md 记录）_"
    v = version.lstrip("v")
    return f"""## 群聊守护 v{v}

### 下载

| 文件 | 说明 |
|---|---|
| `wxmon-qt-{v}-win64.exe` | **纯 exe 单文件**：下载即用，不用解压。每次启动会把约 225MB 自解压到 %TEMP%（杀软扫描时约 12 秒） |
| `wxmon-qt-{v}-win64.7z` | **目录版**（推荐日常用）：解压一次，之后启动约 2 秒 |

首次启动会在 exe 同目录生成 `config/`，按需修改监控群与推送通道。
详细说明见 [README](https://github.com/jayjayleung/wechat-group-monitor#readme)。

### 更新内容

{body}
"""


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: release_notes.py <version> [output_path]", file=sys.stderr)
        return 2
    version = sys.argv[1].lstrip("v")
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "release_notes.md"
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    out.write_text(build(version, changelog), encoding="utf-8")
    print(f"release notes -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
