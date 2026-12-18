"""配置加载。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


@dataclass
class WcfConfig:
    host: Optional[str] = None
    port: int = 10086
    debug: bool = False
    # 微信版本，sdk 不匹配时可覆盖，如 "3.9.12.17"
    wx_version: Optional[str] = None
    # 客户端实现：auto（自动检测）/ wcferry（3.9.x Hook）/ db4（4.x 本地库轮询）
    client: str = "auto"
    # 4.x 数据目录（形如 D:\xwechat_files\<wxid>_xxxx\db_storage），留空自动探测
    db_root: Optional[str] = None


@dataclass
class MonitorConfig:
    # 要监控的群：roomid（xxx@chatroom）或群名称，留空 = 全部群
    rooms: list[str] = field(default_factory=list)
    # 全量 diff 兜底轮询间隔（秒），0 关闭
    poll_interval: int = 300
    # 是否监听系统消息（事件驱动）
    event_driven: bool = True
    # 收到退群系统消息后，等多久再去拉成员列表（秒），给微信一点同步时间
    settle_delay: float = 1.5
    # 同一 (群, 人, 动作) 的去抖窗口（秒）
    dedup_window: int = 120
    # 忽略的 wxid（例如机器人自己）
    ignore_wxids: list[str] = field(default_factory=list)
    # 只看退群/被踢，忽略进群
    only_exit: bool = True
    # 启动时补报停机期间的变化（save_config_file 会写这一项）
    report_startup_changes: bool = True
    # 撤回消息监听：关闭后不再缓冲原文、不再上报撤回事件
    recall_monitoring: bool = False


@dataclass
class NotifyConfig:
    channels: list[dict[str, Any]] = field(default_factory=list)
    # 被踢时是否 @所有人
    at_all_on_kick: bool = False
    # 发送失败重试次数
    retries: int = 2
    timeout: int = 10


@dataclass
class StorageConfig:
    db: str = "state.db"
    # 首次见到群时是否把「不告警，只建快照」的基线写入
    baseline_silent: bool = True


@dataclass
class AppPrefs:
    """与业务无关的本机偏好（yaml 里的 prefs 段）。"""
    # 开机自启：Windows 下写 HKCU\...\Run 注册表项
    autostart: bool = False
    # 主题：dark / light / system（跟随系统）
    #
    # 为什么不放浏览器 localStorage：QtWebEngine 的 Local Storage 是 LevelDB，
    # 跑久了会退化 —— 实测累积后第一次 getItem 卡 5.5 秒，整个首屏从 2.5s
    # 变成 8s。放 yaml 里既稳定又能跟着配置一起备份。
    theme: str = "dark"


@dataclass
class AppConfig:
    wcf: WcfConfig = field(default_factory=WcfConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    prefs: AppPrefs = field(default_factory=AppPrefs)
    base_dir: Path = field(default_factory=Path.cwd)
    config_path: Optional[Path] = None

    @property
    def db_path(self) -> Path:
        p = Path(self.storage.db)
        return p if p.is_absolute() else self.base_dir / p


def _build(cls, data: dict[str, Any]):
    if not isinstance(data, dict):
        return cls()
    allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
    return cls(**{k: v for k, v in data.items() if k in allowed})


DEFAULT_CONFIG_TEXT = """\
# wxmon 配置（首次启动自动生成，改完重启生效）
wcf:
  host: 127.0.0.1
  port: 10086
  debug: false
  # auto = 自动检测（微信 4.x 走本地库轮询，3.9.x 走 wcferry）
  # wcferry = 强制 3.9.x Hook 模式；db4 = 强制 4.x 本地库模式
  client: auto
  # 4.x 数据目录，留空自动探测（形如 D:\\xwechat_files\\wxid_xxx\\db_storage）
  db_root: null

monitor:
  # 填 roomid 或群名；留空 [] 则启动后在 UI 的「管理群」里勾选
  rooms: []
  poll_interval: 300
  event_driven: true
  settle_delay: 1.5
  dedup_window: 120
  only_exit: true
  report_startup_changes: true
  # 撤回消息监听（含原文缓冲），关了就只报退群/进群
  recall_monitoring: false
  ignore_wxids: []

notify:
  at_all_on_kick: false
  retries: 2
  timeout: 10
  channels:
    - type: console
    # - type: feishu
    #   webhook_env: FEISHU_WEBHOOK

storage:
  db: "state.db"

prefs:
  # 开机自启（设置页可切）
  autostart: false
  # 主题：dark / light / system（system = 跟随 Windows 深浅色）
  theme: dark
"""


def write_default_config(path: str | os.PathLike) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(DEFAULT_CONFIG_TEXT, encoding="utf-8")
    return p


def load_config(path: str | os.PathLike) -> AppConfig:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"配置文件不存在: {p}")

    with p.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    cfg = AppConfig(base_dir=p.parent, config_path=p)
    cfg.wcf = _build(WcfConfig, raw.get("wcf"))
    cfg.monitor = _build(MonitorConfig, raw.get("monitor"))
    cfg.notify = _build(NotifyConfig, raw.get("notify"))
    cfg.storage = _build(StorageConfig, raw.get("storage"))
    cfg.prefs = _build(AppPrefs, raw.get("prefs"))

    # 环境变量覆盖，方便不写明文到 yaml
    if os.getenv("WCF_HOST"):
        cfg.wcf.host = os.getenv("WCF_HOST")
    if os.getenv("WCF_PORT"):
        cfg.wcf.port = int(os.getenv("WCF_PORT"))
    if os.getenv("WCF_WX_VERSION"):
        cfg.wcf.wx_version = os.getenv("WCF_WX_VERSION")

    # webhook 类通道支持从环境变量注入，避免密钥入库
    for ch in cfg.notify.channels:
        env_key = ch.get("webhook_env")
        if env_key and not ch.get("webhook"):
            ch["webhook"] = os.getenv(env_key, "")
        tok_key = ch.get("token_env")
        if tok_key and not ch.get("bot_token"):
            ch["bot_token"] = os.getenv(tok_key, "")

    return cfg


def save_config_file(cfg: AppConfig) -> Path:
    """把当前配置写回 yaml（管理群保存时调用）。"""
    p = cfg.config_path or Path(cfg.base_dir) / "config.yaml"
    data = {
        "wcf": {
            "host": cfg.wcf.host,
            "port": cfg.wcf.port,
            "debug": cfg.wcf.debug,
            "client": cfg.wcf.client,
            "db_root": cfg.wcf.db_root,
        },
        "monitor": {
            "rooms": list(cfg.monitor.rooms),
            "poll_interval": cfg.monitor.poll_interval,
            "event_driven": cfg.monitor.event_driven,
            "settle_delay": cfg.monitor.settle_delay,
            "dedup_window": cfg.monitor.dedup_window,
            "only_exit": cfg.monitor.only_exit,
            "report_startup_changes": cfg.monitor.report_startup_changes,
            "recall_monitoring": getattr(cfg.monitor, "recall_monitoring", False),
            "ignore_wxids": list(cfg.monitor.ignore_wxids),
        },
        "notify": {
            "channels": cfg.notify.channels,
            "retries": cfg.notify.retries,
            "timeout": cfg.notify.timeout,
        },
        "storage": {"db": cfg.storage.db},
        "prefs": {
            "autostart": bool(getattr(cfg.prefs, "autostart", False)),
            "theme": getattr(cfg.prefs, "theme", "dark"),
        },
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False, width=120)
    return p
