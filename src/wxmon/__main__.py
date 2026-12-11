import sys, os, traceback

# 把错误日志写到项目根目录，方便定位启动问题
LOG_PATH = os.path.join(os.path.dirname(sys.executable), "wxmon_error.log") if getattr(sys, "frozen", False) else None

from wxmon.cli import main

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        tb = traceback.format_exc()
        if LOG_PATH:
            try:
                with open(LOG_PATH, "a", encoding="utf-8") as f:
                    f.write(tb + "\n")
            except Exception:
                pass
        print(tb)
        raise
