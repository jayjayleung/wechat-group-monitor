"""一次性回填：给已监控群的所有成员抓 alias/头像 md5 写进 profiles 表。

用法：
  python scripts/backfill_profiles.py [--db PATH] [--db-root PATH]

只读微信库；写本地 state.db 的 profiles 表。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from wxmon.config import load_config          # noqa: E402
from wxmon.storage import Store               # noqa: E402
from wxmon.wxclient_factory import create_wx_client  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path(__file__).resolve().parents[1]
                                            / "config" / "config.yaml"))
    ap.add_argument("--limit-rooms", type=int, default=0, help="只处理前 N 个群（调试用）")
    args = ap.parse_args()

    cfg = load_config(args.config)
    store = Store(cfg.db_path)
    client = create_wx_client(cfg.wcf)
    client.connect()

    rooms = store.all_room_ids()
    if args.limit_rooms:
        rooms = rooms[:args.limit_rooms]
    print(f"回填 {len(rooms)} 个群的成员档案…", flush=True)

    t0 = time.time()
    total_members = total_aliases = total_md5 = 0
    for i, rid in enumerate(rooms, 1):
        try:
            members = client.get_members(rid)
        except Exception as e:
            print(f"  [!] {rid}: {e}")
            continue
        if not members:
            continue
        wxids = list(members)
        total_members += len(wxids)
        try:
            prof = client.get_profiles(wxids)
        except Exception as e:
            print(f"  [!] profiles {rid}: {e}")
            continue
        if prof:
            store.upsert_profiles(list(prof.values()))
            total_aliases += sum(1 for p in prof.values() if p.get("alias"))
            total_md5 += sum(1 for p in prof.values() if p.get("head_md5"))
        if i % 20 == 0 or i == len(rooms):
            print(f"  [{i}/{len(rooms)}] 成员 {total_members} | "
                  f"微信号 {total_aliases} | 头像 {total_md5}", flush=True)

    dt = time.time() - t0
    print(f"\n完成 {dt:.1f}s  成员 {total_members}  "
          f"微信号 {total_aliases} ({total_aliases*100//max(1,total_members)}%)  "
          f"头像 {total_md5} ({total_md5*100//max(1,total_members)}%)")

    # 顺带预拉一批头像到内存（验证可读）
    try:
        sample = [r[0] for r in store._conn.execute(  # noqa: SLF001
            "SELECT wxid FROM profiles WHERE head_md5 != '' LIMIT 5").fetchall()]
        if sample:
            got = client.get_avatars(sample)
            print(f"头像读取验证: {len(got)}/{len(sample)} 命中，"
                  f"字节 {sum(len(v) for v in got.values())}")
    except Exception as e:
        print("头像读取验证失败:", e)

    client.cleanup()
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())