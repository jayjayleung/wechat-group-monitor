# 微信群成员变动监控（退群 / 被踢 实时告警）

监控指定微信群里**谁退群、谁被踢、谁进群**，解析出成员昵称与 wxid，推送到飞书 / 企业微信 / 钉钉 / Telegram / Server酱 / 自建 Webhook，并落库可查历史。自带 Web 控制台与 PySide6 桌面端。

**双版本支持**：微信 3.9.x（wcferry Hook，1~2 秒实时）与微信 4.x（本地数据库 + WAL 监听，亚秒级），自动检测。

![主界面](docs/screenshots/02-wide.png)

<details>
<summary>更多截图</summary>

![窄窗口](docs/screenshots/03-narrow.png)

</details>

```
微信 3.9.x ──→ wcferry Hook ──→ ① 10000 系统消息（1~2 秒）
                                    └──→ ② 成员列表 diff（兜底）

微信 4.x  ──→ SQLCipher 只读库 ──→ ① message.db 系统消息（WAL 变化触发，<1 秒）
                                    └──→ ② contact.db 成员 diff（兜底）
                        ↓
                  事件去抖 + 绑定 wxid
                        ↓
                  SQLite 落库 + 多通道推送
```

> **下载**：[最新 Release（Windows 免安装包）](https://github.com/jayjayleung/wechat-group-monitor/releases/latest)
> —— 两种任选：`wxmon-qt-x.y.z-win64.exe` **纯 exe，下载即双击**（每次启动自解压，约 12 秒）；
> `wxmon-qt-x.y.z-win64.7z` 目录版（解压一次，启动约 2 秒，推荐日常用）。
> 首次运行会自动生成 `config/config.yaml`。更新内容见 [CHANGELOG](CHANGELOG.md)。
>
> 源码运行见下方「3. 快速开始」。

## 0. 版本支持矩阵

| 微信版本 | 实现 | 实时性 | 需要 wcferry | 需要额外运行时 |
|---|---|---|---|---|
| 3.9.x | wcferry Hook | 1~2 秒 | ✅ | .NET Framework 4.8 |
| 4.x（4.0 ~ 4.2+） | 本地 SQLCipher 库 + WAL 监听 | <1 秒（消息）/ 5 分钟（成员 diff 兜底） | ❌ | 无 |

4.x 模式原理（全只读，不注入进程、不改微信文件）：

1. 扫描 `Weixin.exe` 内存中的 `com.Tencent.WCDB.Config.Cipher` 对象，解出每个库的 32 字节 SQLCipher key（page1 HMAC 校验后才采用）
2. 用 `sqlcipher3` 直接打开 `contact.db` 读群列表/群成员（`chat_room` + `chatroom_member` + `name2id`）
3. 监听 `message_N.db-wal` 的文件变化，变化后立即查各群 `Msg_<md5(roomid)>` 表的 `type=10000` 系统消息（zstd 解压）

## 1. 能力

| 事件 | 是否支持 | 说明 |
|---|---|---|
| 主动退群 | ✅ | 系统消息 + 轮询双路 |
| 被管理员/群主移出 | ✅ | 同时记录操作人 |
| 有人进群 | ✅ 可开 | 默认关闭（`only_exit: true`） |
| 机器人账号自己被踢 | ✅ | 单独告警，避免静默失联 |
| 停服期间的变化 | ✅ | 重启时比对上次快照补报 |
| 历史查询 | ✅ | `python -m wxmon history` |

## 2. 技术路线

微信**个人号没有官方的群成员变动事件接口**（企业微信只有「客户群」有 Webhook 回调，且拿不到内部群）。所以只能：

1. **PC 微信 Hook**（3.9.x，WeChatFerry）：注入 `WeChatWin.dll`，从内部拿消息流与成员列表 —— 最稳、最快、可拿 wxid。
2. **本地数据库 + WAL 监听**（4.x，本项目的 `db4` 实现）：内存扫 key + SQLCipher 只读查询 + `-wal` 文件变化触发，不注入、不改文件。
3. Android Xposed / LSPosed：hook `com.tencent.mm` 消息回调，真机常驻。
4. 协议框架（wechaty puppet / ipad 协议）：需付费 token，且协议端风控更严。

本项目主实现是方案 1（3.9.x）与方案 2（4.x），`scripts/` 下附了方案 3、4 的可用骨架。

## 3. 快速开始

### 3.1 环境

- Windows 10/11
- Python 3.10 ~ 3.13
- 微信 PC 版：**3.9.x**（走 Hook）或 **4.x**（走本地库，推荐）

### 3.2 安装

```bat
cd wechat-group-monitor
python -m venv .venv
.venv\Scripts\activate
pip install -e .          :: 推荐：装成本地包，之后可直接 python -m wxmon
:: 或者：pip install -r requirements.txt  + set PYTHONPATH=src
```

### 3.3 先自检（不需要微信）

```bat
set PYTHONPATH=src
python -m wxmon simulate --notify
```

会跑 10 条系统消息样例解析 + 一次测试推送。看到 `10/10 条解析成功` 说明解析器正常。

### 3.4 配置

```bat
copy config\config.example.yaml config\config.yaml
```

至少改两处：

```yaml
monitor:
  rooms:
    - "12345678@chatroom"   # 或直接写群名称
notify:
  channels:
    - type: feishu
      webhook: "https://open.feishu.cn/open-apis/bot/v2/hook/xxxx"
    - type: console
```

不知道 roomid？跑：

```bat
python -m wxmon rooms
```

会打印所有群名 + roomid。`monitor.rooms` 留空 `[]` 表示监控全部群；
**微信 4.x 用户群通常很多（200+），留空时不会自动全选**——启动后在 Web 界面
「管理群」里点选即可（选择会写回 `config.yaml`）。

### 3.5 启动

```bat
python -m wxmon run
```

启动日志会显示监控了哪些群、每个群多少人。之后有人退群，`console` 通道立刻打印，其它通道同步推送。

## 3.6 微信 4.x 专项说明

首次启动会扫描微信进程内存取数据库 key（约 5~10 秒），成功后缓存到
`%LOCALAPPDATA%\wxmon\w4keys.json`，之后启动秒开；微信升级/换账号/key 轮换时
缓存会自动失效并重新扫描。

```bat
python -m wxmon ui --open        :: 4.x 直接可用，无需 wcferry
python -m wxmon members "群名"    :: 从 contact.db 读成员
python -m wxmon rooms            :: 从 chat_room 读群列表
```

排错：

| 症状 | 原因 / 解决 |
|---|---|
| `找不到微信 4.x 数据目录` | 在 `config.yaml` 用 `wcf.db_root` 指定 `...\xwechat_files\<wxid>_xxx\db_storage` |
| `未取到微信 4.x 数据库 key` | 微信需已登录并运行；必要时以管理员身份启动 |
| 消息监听没触发 | 先确认群已在「管理群」中；再确认该群有 `Msg_<md5>` 消息表 |
| 读库报 `file is not a database` | key 缓存过期，删掉 `%LOCALAPPDATA%\wxmon\w4keys.json` 重启 |

4.x 已知限制：

- 消息检测靠 `-wal` 文件变化触发（实测 113ms 触发）+ 5 秒兜底全扫；正常延迟 <1 秒，极端情况（WAL 被 checkpoint）最多 5 秒
- 不支持"操作人"解析（4.x 系统消息文本里没有），只报成员与动作
- 微信 4.x 升级可能改变内存结构 → key 扫描需要更新版本 profile

## 4. 命令

```bat
python -m wxmon run                 :: 启动监控（命令行模式）
python -m wxmon ui --open           :: 启动 Web 控制台（推荐）
python -m wxmon app --open          :: 启动桌面端（窗口 + 系统托盘）
python -m wxmon ui --demo --open    :: 演示模式，不需要微信
python -m wxmon rooms               :: 列出群和 roomid
python -m wxmon members "群名"       :: 打印某群成员（wxid + 昵称）
python -m wxmon parse 你将张三移出了群聊   :: 单条消息解析测试
python -m wxmon simulate            :: 离线自检
python -m wxmon simulate --notify   :: 自检 + 推送测试
python -m wxmon history --limit 50  :: 最近 50 条事件
```

> `parse` 支持带引号和不带引号两种写法。Windows 终端里想测带引号的原文，建议用管道：
> `'通过"张三""李四"退出了群聊' | python -m wxmon parse` 之类会被 shell 改写，
> 最省事的做法是直接 `echo 原文 | python -m wxmon parse`（无参数时从 stdin 读）。

## 5. 配置详解

```yaml
monitor:
  rooms: []              # 群 roomid 或群名；空 = 全部群
  poll_interval: 300     # 全量 diff 间隔（秒），0 关闭
  event_driven: true     # 监听 10000 系统消息
  settle_delay: 1.5      # 收到消息后等多久再拉成员列表
  dedup_window: 120      # 同一人同一动作去抖窗口（秒）
  only_exit: true        # 只报退群/被踢
  report_startup_changes: true   # 启动时补报停机期间变化
  ignore_wxids: []       # 忽略的 wxid
```

**关于 `poll_interval`**：系统消息在少数情况下会漏（比如手机端操作后 PC 端未同步、或客户端重登）。轮询层做全量 diff 保证不漏人，代价是每次拉一遍成员列表。群多时调到 `600`，群少可以 `120`。

**关于 `dedup_window`**：事件驱动和轮询会同时看到同一次退群，靠这个窗口去重。一次退群可能在 1 秒内被报两次（一次只有昵称、一次绑定上 wxid），窗口内只推第一条。

### 通道配置

| type | 必填 | 说明 |
|---|---|---|
| `console` | - | 打印到终端，调试用 |
| `feishu` | `webhook`，可选 `secret` | 飞书群自定义机器人；开了签名校验才填 secret |
| `wecom` | `webhook` | 企业微信群机器人 |
| `dingtalk` | `webhook`，可选 `secret` | 钉钉自定义机器人 |
| `telegram` | `bot_token`、`chat_id` | 可填群组 id（负数） |
| `serverchan` | `sendkey` | Server酱 |
| `webhook` | `url`、可选 `headers` | POST 结构化 JSON，接自建服务 / n8n |
| `file` | `path` | 追加 JSONL |

密钥不想写进 yaml：用 `webhook_env: FEISHU_WEBHOOK` 或 `token_env: TG_TOKEN`，程序从环境变量读。

推送效果：

```
🚪 【主动退群】
群聊：示例技术群
成员：张三（wxid_abc123）
时间：2026-12-01 16:10:53
```

```
👢 【被移出群聊】
群聊：示例技术群
成员：李四（wxid_def456）
操作人：群主
时间：2026-12-01 16:11:20
```

## 6. Web 控制台

不想看命令行日志的话，用内置的 Web UI。前端是原生 HTML/CSS/JS，**没有构建步骤**，也不需要 Node。

```bat
python -m wxmon ui --open           :: 真实模式，自动开浏览器
python -m wxmon ui --demo --open     :: 演示模式：假数据，不需要微信
```

![控制台](docs/screenshots/02-wide.png)

| 区域 | 能做什么 |
|---|---|
| 顶部指标 | 今日退群 / 今日事件 / 监控群数 / 覆盖成员数，实时更新 |
| 左下角 | 近 24 小时退群趋势柱状图 + 连接状态灯 |
| 左侧群列表 | 点击筛选该群事件；徽标是 24 小时内退群数；**双击**看成员名单 |
| 事件流 | SSE 实时推送，新事件高亮 1.8 秒后淡出 |
| 筛选 | 全部 / 主动退群 / 被踢 / 进群，加昵称、wxid、群名搜索 |
| 刷新 | 立刻拉一次成员列表做全量比对，不用等轮询 |
| 告警开关 | 临时停掉外部推送（飞书/钉钉等），页面照常记录 |
| 管理群 | 勾选要监控的群，保存后立即生效并写回 `config.yaml` |


### 6.1 外部推送开关

`告警开/关` 只影响**发往飞书、钉钉这些外部通道**的消息，事件照常入库、照常显示在页面上。排查问题时不用去改配置文件。

### 6.2 深链

URL 参数可以直接定位视图，方便收藏：

```
/?room=demo2@chatroom            # 只看某个群
/?action=kick                    # 只看被踢的
/?open=members&room=<room_id>    # 直接打开成员抽屉
/?open=manage                    # 直接打开「管理群」
/?nosse=1                        # 关闭 SSE，改 5 秒轮询（代理阻断长连接时用）
```

## 7. 桌面端（PySide6 原生窗口）

`python -m wxmon app` 启动原生桌面程序：**纯 Qt 控件、无 HTTP 端口、无 WebView**。

| 特性 | 说明 |
|---|---|
| 窗口 | PySide6（Qt）原生窗口，深色主题，统计卡片 + 群列表 + 事件流 |
| 无端口 | UI 直连 monitor/store（Qt 信号桥接），不监听任何 TCP 端口 |
| 托盘 | QSystemTrayIcon：显示/告警开关/退出；关窗最小化到托盘 |
| 管理群 | 右上「管理群」勾选，保存写回 config.yaml 并立即生效 |
| 推送开关 | 托盘菜单勾选 |
| 双版本微信 | 3.9.x（wcferry）/ 4.x（本地库）自动选择 |

打包（默认 onedir 目录版，启动约 2 秒）：

```bat
pyinstaller --clean --noconfirm wxmon-qt.spec
:: 产物 dist\wxmon-qt\ 整个目录分发；双击 wxmon-qt.exe 即用
:: 目标机器无需 Python / .NET / WebView2；首次运行自动生成 config\config.yaml
```

单文件便携版（每次启动要把 225MB 自解压到 %TEMP%，实测 12 秒以上）：

```bat
set WXMON_ONEFILE=1
pyinstaller --clean --noconfirm wxmon-qt.spec
:: 产物 dist\wxmon-qt.exe（单个文件）
```

回退路径：`--browser`（浏览器模式，起本地端口访问 Web 控制台）。

打包依赖 `.NET` / `WebView2` 的情况已不再需要 —— 桌面端是纯 PySide6。

## 8. 长期运行

### 8.1 后台常驻（任务计划）

```powershell
# 以管理员身份
$action  = New-ScheduledTaskAction -Execute "C:\path\to\.venv\Scripts\python.exe" `
           -Argument "-m wxmon app --minimized --no-browser" -WorkingDirectory "C:\path\to\wechat-group-monitor"
$trigger = New-ScheduledTaskTrigger -AtLogOn
$setting = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "wxmon" -Action $action -Trigger $trigger -Settings $setting -RunLevel Highest
```

### 8.2 前置条件

- 微信 PC 客户端必须**保持登录**（锁屏可以，退出登录不行）
- 微信和监控程序不可多开冲突
- 首次运行 `wcferry` 会释放 `sdk.dll` 到临时目录，杀软可能拦，加白名单

## 9. 版本对应（重点）

### 9.1 微信 3.9.x（wcferry 路径）

`wcferry` 与微信版本强绑定。装完后先验证：

```bat
python -c "from wcferry import Wcf; w=Wcf(); print(w.is_login())"
```

报「版本不匹配 / 无法注入」时按顺序排查：

1. 微信必须是 **3.9.x**（3.9.2.23 / 3.9.10.27 / 3.9.12.17 等）
2. 编辑 `site-packages/wcferry/config.py` 的 `WCF_VERSION` 改成你实际的微信版本
3. 关掉微信自动更新（否则半夜升级直接断监控）

### 9.2 微信 4.x（本地库路径）

不需要 wcferry，走 SQLCipher 只读。key 扫描的版本 profile 在
`src/wxmon/_v4/profiles.py`，当前已实测 **4.2.0.53**；腾讯若改内存结构，
在该文件里更新 `CONFIG_CIPHER_MASK` 与偏移即可（候选 key 一律用 page1 HMAC
校验，不会误用错误 key）。

## 10. 风控与稳定性

- **用小号 / 独立设备跑**，不要用主账号。Hook 属于非官方注入，存在被判定异常的可能。
- **微信 3.9.x 关闭自动更新**，版本漂移是这类方案最常见的挂掉原因。
- **4.x 只读模式风险更低**：不注入进程、不修改微信文件，仅读内存与本地库。
- 监控程序加**掉线自愈**：`run.bat` 里 while 循环重启。

## 11. 替代实现

| 路径 | 文件 | 适用 |
|---|---|---|
| Android Xposed | `scripts/xposed_GroupMonitor.java` | 手机常驻，无需 PC 微信 |
| wechaty（Node） | `scripts/wechaty-monitor.mjs` | 已有 wechaty puppet token |
| 企业微信客户群 | 官方回调 | 仅「客户群」 |

## 12. 已知限制

1. **拿不到手机端「仅自己可见」的操作**：所有数据都来自 PC 端同步。
2. **wxid 绑定依赖昵称匹配**：同一群里有重名时，会退化为「只报昵称」。
3. **不是审计工具**：只是通知，不做留存合规。

### 12.1 撤回消息：文字可得，媒体文件不可得

> **默认关闭**（monitor.recall_monitoring: false）。开启后会持续缓冲
> 普通消息原文用于撤回还原，代价是内存与写入开销。

撤回事件会记录「谁撤回了什么」。**文字内容能完整还原**。

订阅号 / 链接 / 文件 / 小程序等 appmsg 类消息能拿到 <title>，
通常是内容概要（例如 [文件] 270K Plus搭配B860主板可以吗？）。

**真正只有元信息的是图片 / 语音 / 视频 / 表情** —— 它们的实际字节
取不到，只能给出尺寸、时长、大小。这不是 bug，是微信的存储设计决定的。

**实际输出示例**

```
[图片] 65×144 3KB
[语音] 6.0″
[视频] 7″ 162×288
[表情] doge
[文件] 季度报告.pdf · 2.8MB
[链接] 好文推荐
[位置] 深圳市南山区
```

**为什么取不到**（逐条验证过）

| 尝试路径 | 结果 |
|---------|------|
| 本地缓存 `msg/attach/<md5(room)>/<年月>/Img/<md5>.dat` | 目录规则正确（`md5(room_id)` 能对上），但近 30 天 80 条图片消息 **0 命中** |
| 换哈希 `originsourcemd5` / `cdnthumbmd5` 再搜 | 同样 0 命中 |
| 反向：拿磁盘上 504,286 个 `.dat` 的文件名去 169 个 `Msg_` 表搜 | 全部对不上 |
| 全盘按消息 md5 搜 `D:\xwechat_files`（含另一账号目录） | 无同名文件 |
| 视频：`msg/video` 下 30,717 个 `.jpg` + 7,728 个 `.mp4` 是明文 | 但都是 2020～2023 年的旧缓存，近 30 天 139 条视频消息 0 命中 |
| CDN：解析 `cdnthumburl`（194 位 hex） | 只是 CDN 定位参数（UUID + 密钥），**不含域名/路径/rkey**，无法单独拼出地址 |

**微信的实际行为**

- 图片/语音不落盘，只存 CDN 定位参数；**你点开才下载**，且下到临时缓存、过期清理
- 撤回后服务器删除文件
- 你自己发的图在 PC 端也不留原图（原图在手机）

所以：**撤回那一刻你在群里看到的图，是微信在内存里渲染的，从未写到磁盘。**

**唯一理论路径**：Hook 微信客户端（DLL 注入）调用其
`DownloadCDNFile` 接口。WeChatFerry 只支持 3.9.x，4.2 尚不成熟，
且有封号风险 —— 不建议为一个预览功能承担。

**如果确实需要留下图片证据**：在撤回前手动保存/截图，或让群友转发。
程序这边能提供的确定性信息是：**图片尺寸、文件大小、发生时间、撤回者**。

### 12.2 自己撤回的消息显示为「我」

微信给当前登录用户用的内部代号是 `tmessage`（`name2id` 表里
`rowid=2` 那一行），而且**自己发的消息内容不带 `wxid_xxx:` 前缀**。
两处线索都要认，否则会把「自己」误判成未知成员。

当前版本已处理：自己的撤回事件记录为
`name="我"`、`wxid=<自己的 wxid>`。

## 13. 目录结构

```
wechat-group-monitor/
├── src/wxmon/
│   ├── cli.py                 # 命令行入口（run / ui / app / rooms / simulate …）
│   ├── config.py              # 配置加载与校验
│   ├── models.py              # MemberEvent 等数据模型
│   ├── parser.py              # 群系统消息解析（退群 / 被踢 / 入群 / 撤回）
│   ├── monitor.py             # 双路检测：事件驱动 + 轮询兜底
│   ├── storage.py             # SQLite：事件、成员快照、档案、原文缓冲
│   ├── notify.py              # 告警通道分发
│   ├── notifier.py            # 各通道实现（飞书 / 企微 / 钉钉 / TG / Server酱）
│   ├── wxclient.py            # 3.9.x 通道（WeChatFerry Hook）
│   ├── wxclient_v4.py         # 4.x 通道（SQLCipher 本地库 + WAL 监听）
│   ├── wxclient_factory.py    # 按微信版本自动选通道
│   ├── desktop_qt.py          # 当前桌面壳（PySide6 + QtWebEngine + 托盘）
│   ├── webbridge.py           # wxmon:// 协议与本地 API（QtWebEngine 用）
│   └── web/
│       ├── app.py             # FastAPI（浏览器模式）
│       └── static/            # 前端：index.html / style.css / app.js
├── assets/png/                # 图标各尺寸（16~1024）与告警版
├── scripts/                   # 构建与数据工具
│   ├── render_icons_unified.py   # 图标渲染（同一母版出全尺寸 + ICO）
│   ├── backfill_profiles.py      # 成员档案回填（微信号 / 头像 / 性别）
│   ├── audit_logo.py             # 图标一致性审计
│   ├── compare_logo.py / make_logo_sheet.py
│   ├── logo_variants*.py         # 图标方案对比（设计过程留档）
│   ├── run.bat                   # Windows 启动脚本
│   ├── make_social_preview.py    # 生成仓库分享图（1280x640）
│   ├── wechaty-monitor.mjs       # 替代方案参考（Node）
│   └── xposed_GroupMonitor.java  # 替代方案参考（Android）
├── tests/                     # pytest 单元测试（70 个用例）
├── docs/design/
│   ├── grouptrace-spec.md        # 设计规范
│   ├── implementation-status.md  # 实现现状与验收记录
│   ├── grouptrace-mockup.html    # 视觉探索稿
│   └── logo-sheet.png            # 品牌图标展示
├── config/config.example.yaml # 配置模板（真实 config.yaml 已 gitignore）
├── icon.ico / icon-alert.ico / logo.png
├── wxmon-qt.spec              # PySide6 桌面端打包
├── version_info.txt           # Windows 文件属性
├── pyproject.toml / requirements.txt
├── LICENSE
└── README.md
```

### 跑测试

```bat
python -m pytest tests -q
```

### 生成演示数据库（无需微信）

```bat
python -m wxmon simulate --db config/state-demo.db
```

### 数据脱敏说明

仓库内的脚本、文档、演示数据均使用 `wxid_demo0000000001`、`示例技术群`
这类占位符。**以下内容不会进仓库**（见 `.gitignore`）：

- `config/config.yaml`（含真实群列表与路径）
- `config/state.db*`（含真实群名、成员昵称、事件）
- `config/pins.json`、`config/logs/`
- 任何运行期截图
