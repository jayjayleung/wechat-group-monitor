# 群聊守护 v1.0 · 实现现状

> 设计基准：`grouptrace-mockup.html`（视觉探索稿）
> 本文档记录**实际实现**与设计稿的差异、功能清单、验收结果。
> 最后更新：2026-12-09

---

## 一、与设计稿的差异（有意为之）

| 设计稿 | 实际实现 | 原因 |
|--------|---------|------|
| 顶部含铃铛 + 齿轮 + 窗口按钮（— □ ✕） | **全部移除**，只保留信息展示 | 铃铛/齿轮与左侧导航重复；窗口按钮与 Windows 系统标题栏重复且无效 |
| 无系统标题栏（一栏式） | 保留系统原生标题栏 | QtWebEngine 不支持 `-webkit-app-region`，自绘拖拽+缩放需手写约 200 行且有边界 bug 风险 |
| 详情面板固定 320px 三栏 | ≥980px 三栏；<980px 改为**浮层抽屉** | 窄窗口下直接隐藏会丢失功能 |
| 事件列表无日期分组 | **按天分组 + 可折叠** | 天数一多时线性列表会崩；默认只展开今天 |
| 顶部统计卡无涨跌 | 显示**真实涨跌**（今日 vs 昨日同时段） | 无基准时显示 `—`，不编造百分比 |
| 群列表无筛选 | 增加「只看今日有事件」筛选 | 220 群时找活跃群困难 |

---

## 二、功能清单

### 首页 · 实时动态
- 4 张统计卡（今日退群 / 今日事件 / 监控群聊 / 覆盖成员）+ 真实涨跌 + 底部迷你曲线
- 刷新（转圈 + 成功闪绿 + 失败抖动）、告警开关、撤回监控开关（乐观切换 + 失败回滚）
- 5 个筛选 tab（带真实计数）、搜索（300ms 防抖 + 清除 ×）、时间范围（6 档）
- 事件列表：头像、昵称、类型标签、微信号、性别徽标、wxid、群名、操作人、时间
- 日期分组折叠（纯 DOM 切换，不重绘不跳滚动）
- 详情面板：头像、wxid（点击复制）、事件类型、群聊、微信号、性别、时间、描述、群信息、该成员相关事件、上下条导航
- 群列表：真实群名、成员数、24h 退群角标、置顶（右键）、双击看成员
- 近 24h 退群趋势图

### 5 个导航页
| 页面 | 内容 |
|------|------|
| **群聊管理** | 真实 `/api/discover` 全量群；搜索、全选/反选/清空、已选计数、「监控中」角标；保存写回 config.yaml |
| **事件记录** | 类型 tab + 搜索 + 时间范围 + 分页；行点击跳回首页并选中；**导出 CSV**（带 BOM） |
| **通知中心** | 今日概览（4 类型计数）+ **需要关注**（近 24h 退群 Top，单群 ≥5 人标红，点群名跳转）+ 两个推送开关 + 通道配置说明 |
| **软件设置** | 监控行为 / 外观 / 数据路径 / 危险操作（**两段式确认退出**）/ 关于 |
| **账号与服务** | 微信账号、监听服务、数据概况、服务操作 |

### 交互体系
- **按钮状态**：hover / active(下沉 1px) / disabled(0.42) / focus-visible(绿环) / is-busy(转圈) / is-ok(闪绿) / is-err(抖动)
- `withBusy()` 防连点 + 统一反馈
- **键盘**：`/` `f` 聚焦搜索、`↑↓`/`jk` 列表移动、`Enter` 进详情、`Esc` 分层关闭、`r` 刷新、`t` 主题、`?` 帮助
- **加载态**：事件列表 6 行骨架、群列表 4 行骨架、切换筛选出骨架
- **空态 5 种**：无监控群 / 微信离线 / 监听停止 / 有群无事件 / 筛选无结果，各带 CTA
- **错误可恢复**：列表错误态 + 重试、API 失败 toast、SSE 断线**指数退避自动重连**
- **筛选 chip**：群/类型/时间/关键词各自可移除 + 清除全部
- **滚动**：回到顶部、`↑ N 条新事件` 浮标、按筛选组合记忆位置
- **未读**：`lastSeenTs` 真实计算，点通知中心清零，窗口标题带未读数

### 无障碍
- 15 个静态控件 `aria-label`
- 开关 `role="switch"` + `aria-checked`
- 列表 `role="list"`，项 `role="listitem"` + `aria-selected`
- tab `aria-selected`、导航 `aria-current="page"`
- 新事件浮标 `aria-live="polite"`
- `prefers-reduced-motion` 关闭动画

### 响应式
| 断点 | 行为 |
|------|------|
| ≥1280 | 三栏 |
| 980–1279 | 详情 280px、统计字号降档 |
| <980 | 详情变浮层抽屉 + 遮罩 |
| <820 | 统计 2×2、动作列横排 |
| <700 | 侧栏隐藏、顶部精简 |

---

## 三、Logo 与品牌

**分级图标（同一套矢量逻辑）**

| 尺寸 | 绘制 |
|------|------|
| 16 / 20 / 24 / 32 / 40 | 紧凑版：翠绿底 + 白气泡 + 三人 |
| 48 / 64 / 128 / 256 | 标准版：同一主体 + 铃铛 + 简化雷达弧 + 光点 |

`icon.ico` 9 档（≤64 BMP / ≥128 PNG），web 用 `logo.png`(256) / `logo-glyph.png`(96)。

**关键修复**：`SetCurrentProcessExplicitAppUserModelID` —— 不设的话 Windows 会把任务栏图标归到 python.exe。

**品牌文本统一**：窗口标题、应用名、托盘 tooltip、`version_info.txt` 产品名全部改为「群聊守护 / GroupTrace」。

**B 版 AI 玻璃原图**（`icon-master-1254.png`）保留为品牌资产，不用于运行时图标（小尺寸会糊）。

---

## 四、验收记录

| 批次 | 内容 | 断言 |
|------|------|------|
| 一 | 顶部去重、Logo 统一、AppUserModelID、品牌文本、按钮状态 | 18/18 |
| 二 | 键盘导航、骨架、5 空态、错误重试、SSE 重连 | 19/19 |
| 三 | chip、搜索清除、滚动体验、详情增强、未读 | 24/24 |
| 四 | aria 全覆盖、响应式抽屉、减少动效 | 16/16 |
| 导航页 | 5 页切换与功能 | 33/33 |
| 折叠/滚动修复 | 展开保持、群列表跳过重绘、批量推送 | 11/11 |
| 真实数据压测 | 220 群 / 25,634 成员 / emoji 群名 / 300 事件 | 18/18 |
| **合计** | | **139/139** |

压测关键数据：
- 220 群渲染 **60ms**，列表可滚动（sh=11060）
- 64 个超长群名全部 ellipsis 截断
- emoji 群名正常渲染
- 300 条事件渲染 **80ms**
- 列表 / 详情 / 整页均无横向溢出

---

## 五、性能优化（2026-12-09 修复「卡顿 / 无响应」）

用户反馈卡顿，实测 CPU **178%**（4 核合计），逐步定位并修复：

| 瓶颈 | 修复前 | 修复后 | 修复方式 |
|------|--------|--------|---------|
| **`contact` 按 wxid 查询** | ~400ms/次 | **0ms** | contact 表 6.1 万行，**username 无索引**（只有 contact_localType）→ 全表扫描。改为一次性全读进内存（约 570ms，TTL 300s） |
| **`get_members` 三表 JOIN** | **993ms/群** | **0.3ms/群** | 单句 `chat_room ⋈ chatroom_member ⋈ name2id ⋈ contact` 优化器选坏计划 → 拆成「取 member_id → IN 查 name2id → 内存查昵称」 |
| 220 群启动建档 | **218 秒** | **约 1 秒** | 上述两项叠加 |
| **`_msg_poll_loop` stat 风暴** | 1467 次 stat/秒 | 32 次/秒 | 220 群共享 8 个 db 文件，但代码按 220 项逐个 stat → 按 db 去重；轮询 0.3s→0.5s |
| **兜底全扫 SQL** | 46 次/秒 | 7 次/秒 | `_msg_fallback_interval` 5s → 30s（注释本来说的就是 30s，值被改小了） |
| **`wx.profile()`** | 127ms/次 | 0ms（缓存） | 每次都重读微信 exe 的 PE 版本头 → 60s TTL 缓存 |
| **`list_rooms()`** | 553ms/次 | 0ms（缓存） | 打开群管理页就调 → 30s TTL 缓存 |
| **头像首次读取** | 23ms/个 | 0ms | SQLCipher 读 → 加磁盘缓存 |
| **桌面端 5 秒全量轮询** | 每 5s 重绘整个事件列表 | 移除 | 事件由 EventPusher 推送，改为只轮询 status(30s) / rooms+trend(60s) |
| 群列表无变化重绘 | 每次事件后重建 220 节点 | 跳过 | 数据指纹比对 |
| 事件推送 IPC | 每条一次 runJavaScript | 批量一次 | `__wxEmitBatch` |
| 持续 CSS 动画 | 状态点/骨架无限动画 | Qt 下禁用 | 软件渲染下持续重绘吃 CPU |

**最终结果**：空闲 CPU **178% → 3.4~17%**，启动无卡顿。

诊断脚本：`scripts/diag_perf.py`、`diag_members.py`、`diag_sql.py`、`diag_profiles_cover.py`、`diag_sex_probe.py`、`diag_more_sources.py`、`diag_head_url.py`。

---

## 六、日期展开状态修复

**问题**：展开历史日期组后，滚动或刷新会折叠回「只展开今天」。

**两个原因**：
1. 桌面端每 5 秒 `loadEvents(true)` 全量重绘 → 已移除
2. `loadEvents` 重算默认折叠时会覆盖用户手动展开的状态

**修复**：新增 `state.userExpanded` 集合，用户手动展开的组记入其中；重算默认折叠时跳过。用户手动折叠的组同样记录，刷新后保持折叠。

---

## 七、数据可得性（微信号 / 头像 / 性别 / 群头像）

微信本地库只对**加过好友 / 有互动**的人缓存资料，纯陌生人什么都没有。实测：

| 数据 | 来源 | 全库 | 群成员 | 可提升？ |
|------|------|------|--------|---------|
| **微信号** | `contact.alias` | 1,674（2%） | 334（1%） | ❌ 无替代来源 |
| **性别** | `contact.extra_buffer` protobuf **field 2**（0未知/1男/2女） | 2,945（5%） | 1,627 | ❌ 无替代来源 |
| **个人头像** | ① `head_image.db` 缓存<br>② `contact.big_head_url` | ① 2,997（4%）<br>② **60,860（99%）** | ① 1,680（7%）<br>② **21,241（97%）** | ✅ **用 URL 下载** |
| **群头像** | ① `head_image.db`（196 行）<br>② `contact.small_head_url` | ① 196<br>② **145（有 URL 的群）** | 监控群 220 中 **139 有 URL** | ✅ **用 URL 下载** |

### 群头像与个人头像的差异（容易踩坑）

| 字段 | 个人 | 群 |
|------|------|-----|
| `big_head_url` | ✅ 有 | ❌ **全空** |
| `small_head_url` | ✅ 有 | ✅ **只有这个有** |
| `head_img_md5` | ✅ 有 | ❌ 全空 |
| URL 路径 | `/mmhead/ver_1/` | **`/mmcrhead/`**（cr = chatroom） |

所以取群头像必须回落到 `small_head_url`，只看 `big_head_url` 会得到空。

### 性别的发现过程

`contact` 表没有 sex 列，全库表结构里也搜不到。藏在 `extra_buffer` 的 protobuf 里：

```
field 1 = 内部 ID
field 2 = ★性别（0 未知 / 1 男 / 2 女）
field 5 = 国家码（CN / IS / AF / BM / MO）
field 6 = 省份（Guangdong / Sichuan / Anhui）
```

交叉验证：`f2=2` 组昵称偏女性字 **66%**，`f2=1` 组仅 **12%**。样本：f2=2 → 半糖加奶/娇娇/琪琪/朝霞/🦋；f2=1 → 刘腾飞/刘伟城/龙杰伟/Josh。

### 头像从 7% → 97%

`wx.qlogo.cn` 的头像 URL **无需鉴权可直接下载**（实测 PNG/JPEG 均成功，4~23KB）。实现：

- `_contact_mem` 缓存 `big_head_url or small_head_url`（群自动回落 small）
- `/api/avatar/<wxid|room_id>` miss 时入队后台线程下载（限速 50ms/个，不阻塞 Qt 主线程）
- 下载后落盘 `%LOCALAPPDATA%\wxmon\avatars`（md5(id) 命名）
- 前端 `<img>` 失败后自动延迟重试 2 次（1.6s / 2.8s）
- 群列表 / 详情面板群信息卡都显示真实群头像，缺图回落首字母/图标

---

## 八、剪贴板（wxid 复制）

QtWebEngine 里 wxmon:// 不是安全上下文，
avigator.clipboard 被拒，
document.execCommand('copy') 也常静默失败 —— 表现为「点复制没反应」。

修正：前端优先走 GET /api/copy?text=...，由后端写系统剪贴板。

| 层级 | 方式 | 说明 |
|------|------|------|
| ① | **Win32 原生** OpenClipboard + SetClipboardData | 最可靠；关键是必须声明 GlobalAlloc.restype = HGLOBAL，否则 64 位指针被截断 |
| ② | Qt QClipboard.setText + 回读 | 降级路径，5 次重试 |
| ③ | 浏览器 
avigator.clipboard | 仅 Web 模式（localhost 是安全上下文） |

注意：Windows 剪贴板是延迟渲染的，其他程序短暂持有 OpenClipboard
时会返回 OleSetClipboard COM error 0x800401d0，所以写入必须重试 + 回读校验。

验证：6/6 用例通过（含 @openim 格式、中文、空格、特殊字符），
端到端：encodeURIComponent → QUrl → qp() → 剪贴板回读一致。

## 九、单实例

重复双击 exe 会开多个窗口 / 多个托盘图标 / 多个监控线程抢同一个 `state.db`。已用 `QLocalServer` + `QLocalSocket` 解决：

- 启动时先尝试连 `GroupTrace.Desktop.SingleInstance.v1`
- 连上 → 发 `show` 通知已有实例前置窗口 → 本进程立即退出
- 连不上 → 自己起 server（先 `removeServer` 清崩溃残留）
- 检查在**连接微信库 / 建监控线程之前**执行

验证：第二个实例启动后自动退出，输出「群聊守护 已在运行，已切换到已有窗口。」，进程总数保持 1。

---

## 十、未做项

| 项 | 原因 |
|----|------|
| 无边框窗口 | QtWebEngine 不支持 `-webkit-app-region`；需手写拖拽 + 8px 缩放热区 + 贴边吸附 + 多屏 DPI，约 200 行、3~5 处边界 bug 风险 |
| 真实「一键启动监听」 | 监听跑在独立线程/进程，停止后需重启程序；页面里如实说明 |
| 安装包 | 目前是 onedir 免安装目录；如需 Inno Setup / NSIS 另开一轮 |
| 微信号补全 | 微信不提供公开来源，本地只有 2% |
| 性别补全 | 同上，本地只有 5% |

---

## 十一、文件索引

| 文件 | 说明 |
|------|------|
| `src/wxmon/web/static/index.html` | 页面结构（含 5 个导航页容器） |
| `src/wxmon/web/static/style.css` | 全部样式（按钮状态矩阵、响应式、骨架） |
| `src/wxmon/web/static/app.js` | 全部前端逻辑（约 2700 行，含 5 个页面渲染） |
| `src/wxmon/desktop_qt.py` | Qt 壳（无 menuBar、AppUserModelID、托盘告警闪、单实例） |
| `src/wxmon/webbridge.py` | wxmon:// scheme + API 路由（头像含 URL 补全、时间范围、趋势） |
| `src/wxmon/storage.py` | SQLite（profiles 表含 sex、按天聚合、房间活跃度） |
| `src/wxmon/wxclient_v4.py` | 微信 4.x 只读访问（contact 内存缓存、性别 protobuf 解析、get_members 优化） |
| `scripts/render_icons_tiered.py` | 分级图标渲染 + ICO 组装 |
| `scripts/backfill_profiles.py` | 成员档案回填（微信号 / 头像 md5 / 性别） |
| `scripts/diag_*.py` | 性能与数据源诊断工具 |
| `scripts/make_*_test.py` | 各批验收脚本 |
