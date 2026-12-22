/* 群聊守护 - 控制台前端 */
(() => {
  'use strict';

  // ───────── 常量 ─────────
  const LABEL = {
    leave: '主动退群', kick: '被移出群聊', join: '加入群聊',
    recall: '撤回消息', self_leave: '账号被退群', unknown: '其他',
  };
  // 真实标签：poll/startup 来的「成员变少」diff 不到「主动退还是被移出」
  // （微信 4.x 根本不存「X 被移出群聊」系统消息），一律标成「主动退群」是错的 ——
  // 实测用户就被误导过。ts_exact=0（检测时间）时按「退群（可能被移出）」显示；
  // ts_exact=1（来自真实系统消息）才保留「主动退群 / 被移出群聊」。
  function evLabel(ev) {
    const a = ev.action;
    if (a === 'kick') return '被移出群聊';
    if (a === 'leave') return ev.ts_exact === 0 ? '退群（可能被移出）' : '主动退群';
    return LABEL[a] || a;
  }
  const ACCENT = {
    leave: 'var(--orange)', kick: 'var(--red)', join: 'var(--green)',
    recall: 'var(--purple)', self_leave: 'var(--orange)', unknown: 'var(--text-3)',
  };
  const SRC = { poll: '轮询', startup: '启动补报', manual: '手动', event: '' };
  const PAGE = 50;

  // ?nosse=1 时改用轮询，适用于代理阻断 EventSource 的环境
  const NOSSE = new URLSearchParams(location.search).get('nosse') === '1';

  // ───────── 状态 ─────────
  const state = {
    action: '',
    room: '',
    q: '',
    offset: 0,
    total: 0,
    events: [],
    rooms: [],
    stats: {},
    notifyEnabled: true,
    recallMonitoring: true,
    demo: false,
    error: null,
    seen: new Set(),
    pins: new Set(),
    roomRead: {},          // 按群已读：room_id -> 最后已读事件 ts（localStorage 持久化）
    roomQ: '',
    roomOnlyToday: false,
    range: 'all',
    collapsed: new Set(),
    userExpanded: new Set(),   // 用户手动展开过的组：刷新时保持展开，不被默认折叠覆盖
    trend: [],
    trendDays: 14,
    selected: null,       // 当前选中事件
    sortDesc: true,       // 最新在前
    status: {},           // /api/status 原始数据
    page: 'live',
    // ── 加载 / 错误 / 键盘 ──
    loading: true,        // 事件列表加载中（首屏 true，避免白屏）
    loadingRooms: true,   // 群列表加载中
    listError: null,      // 事件列表加载错误
    statusError: null,    // 状态接口错误
    focusIndex: -1,       // 事件列表键盘焦点
    roomFocusIndex: -1,   // 群列表键盘焦点
    sseRetry: 0,          // SSE 重连次数
    sseDown: false,       // SSE 是否断开
    roomsSig: '',         // 群列表数据指纹（避免无变化重绘 220 节点）
    scrollMemo: null,     // 各筛选组合的滚动位置
    newPending: 0,        // 未读新事件数（不在顶部时累计）
  };

  const RANGE_LABEL = {
    all: '全部', today: '今天', yesterday: '昨天',
    '7d': '近 7 天', '30d': '近 30 天', '90d': '近 90 天',
  };

  // ───────── 工具 ─────────
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // 微信本地库没存群名（未保存到通讯录的群，微信界面是服务器实时拉的名字），
  // 这里把裸 ID 换成可读占位
  function roomDisplayName(name, roomId) {
    if (name && name !== roomId) return { unnamed: false, name };
    const num = String(roomId || '').split('@')[0] || String(roomId || '');
    return { unnamed: true, name: `未命名群 ${num}` };
  }

  function fmtTime(ts) {
    const d = new Date(ts * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function fmtDate(ts) {
    const d = new Date(ts * 1000);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    if (sameDay) return '今天';
    const y = new Date(now);
    y.setDate(now.getDate() - 1);
    if (d.toDateString() === y.toDateString()) return '昨天';
    return `${d.getMonth() + 1}/${d.getDate()}`;
  }

  function relTime(ts) {
    if (!ts) return '';
    const diff = Date.now() / 1000 - ts;
    if (diff < 60) return '刚刚';
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    return `${Math.floor(diff / 86400)} 天前`;
  }

  function toast(msg, kind = '') {
    const el = document.createElement('div');
    el.className = 'toast ' + kind;
    el.textContent = msg;
    $('toastWrap').appendChild(el);
    setTimeout(() => {
      el.style.transition = 'opacity .25s, transform .25s';
      el.style.opacity = '0';
      el.style.transform = 'translateY(6px)';
      setTimeout(() => el.remove(), 260);
    }, 2600);
  }

  async function api(path, opts = {}) {
    const r = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...opts,
    });
    if (!r.ok) {
      let detail = r.statusText;
      try { detail = (await r.json()).detail || detail; } catch (_) {}
      throw new Error(detail);
    }
    return r.json();
  }

  /**
   * 统一按钮忙碌/结果状态封装。
   * 防连点 → 禁用 → 转圈 → 成功闪绿环 / 失败抖动 + toast → 恢复
   * @returns 业务返回值；失败时为 undefined（异常已吞，避免调用方崩溃）
   */
  async function withBusy(btn, fn, { errText, quiet } = {}) {
    if (!btn) return fn();
    if (btn.dataset.busy === '1') return;      // 连点保护
    btn.dataset.busy = '1';
    btn.disabled = true;
    btn.classList.add('is-busy');
    try {
      const r = await fn();
      btn.classList.add('is-ok');
      return r;
    } catch (e) {
      btn.classList.add('is-err');
      if (!quiet) toast(errText || e.message || '操作失败', 'err');
      return undefined;
    } finally {
      btn.classList.remove('is-busy');
      btn.disabled = false;
      btn.dataset.busy = '0';
      setTimeout(() => btn.classList.remove('is-ok', 'is-err'), 720);
    }
  }

  /** 节流：同一 key 的短时间重复调用只执行最后一次 */
  const _throttle = new Map();
  function throttle(key, ms, fn) {
    const prev = _throttle.get(key);
    if (prev) clearTimeout(prev);
    _throttle.set(key, setTimeout(() => {
      _throttle.delete(key);
      fn();
    }, ms));
  }

  // ───────── 渲染：统计 ─────────
  function fmtK(n) {
    const v = Number(n) || 0;
    if (v >= 10000) return (v / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return String(v);
  }

  function pct(cur, prev) {
    const a = Number(cur) || 0;
    // 没有对比基准（首次运行/该指标无历史）时不编造百分比
    if (prev === null || prev === undefined) {
      return { txt: '—', cls: 'flat', arrow: '' };
    }
    const b = Number(prev) || 0;
    if (!b) return a ? { txt: '新增', cls: 'up', arrow: '↑' } : { txt: '0%', cls: 'flat', arrow: '—' };
    const d = ((a - b) / b) * 100;
    if (Math.abs(d) < 0.5) return { txt: '0%', cls: 'flat', arrow: '—' };
    return {
      txt: Math.abs(Math.round(d)) + '%',
      cls: d > 0 ? 'up' : 'dn',
      arrow: d > 0 ? '↑' : '↓',
    };
  }

  function renderStats() {
    const s = state.stats || {};
    $('mTodayExit').textContent = s.today_exit ?? 0;
    $('mTodayAll').textContent = s.today_all ?? 0;
    $('mRooms').textContent = s.rooms ?? 0;
    $('mMembers').textContent = fmtK(s.members ?? 0);

    // 趋势：今日 vs 昨日同时段（真实数据，不虚构）
    const pe = pct(s.today_exit, s.yesterday_exit);
    const pa = pct(s.today_all, s.yesterday_all);
    setTrend('trendExit', pe);
    setTrend('trendAll', pa);
    // 覆盖成员没有可靠的历史基准，显示中性（不编造涨跌幅）
    setTrend('trendMembers', { txt: '—', cls: 'flat', arrow: '' });

    // 卡片底部迷你曲线
    renderCardSpark('sparkExit', (s.hourly || []).map((h) => h.count), 'var(--orange)');
    renderCardSpark('sparkAll', (s.hourly || []).map((h) => h.count), 'var(--blue)');
    renderCardSpark('sparkRooms', null, 'var(--green)');
    renderCardSpark('sparkMembers', null, 'var(--purple)');

    // tabs 计数（今日各类型）
    const ba = s.by_action_today || {};
    $('tabN_all').textContent = s.today_all ? `(${s.today_all})` : '';
    ['leave', 'kick', 'join', 'recall'].forEach((k) => {
      const el = $('tabN_' + k);
      if (el) el.textContent = ba[k] ? `(${ba[k]})` : '';
    });

    // 侧栏 24h spark
    if (!state.trend.length) renderSpark(s.hourly || []);
    const st = $('sparkTotal');
    if (st) st.textContent = s.today_exit ?? 0;
  }

  function setTrend(id, p) {
    const el = $(id);
    if (!el) return;
    el.className = 'stat-trend ' + p.cls;
    el.textContent = p.arrow ? `${p.arrow} ${p.txt}` : p.txt;
  }

  // 卡片底部平滑曲线（无数据时画一条平线，不虚构峰值）
  function renderCardSpark(id, values, color) {
    const box = $(id);
    if (!box) return;
    const W = 100, H = 30;
    let pts;
    if (values && values.length) {
      const max = Math.max(1, ...values);
      pts = values.map((v, i) => [i / Math.max(1, values.length - 1), v / max]);
    } else {
      // 用趋势数据兜底；都没有就画平线
      const d = (state.trend || []).map((x) => x.exit || 0);
      if (d.length) {
        const max = Math.max(1, ...d);
        pts = d.map((v, i) => [i / Math.max(1, d.length - 1), v / max]);
      } else {
        pts = [[0, 0.12], [1, 0.12]];
      }
    }
    // Catmull-Rom 简化：折线 + 面积
    const line = pts.map(([x, y], i) => {
      const px = (x * W).toFixed(1);
      const py = (H - 3 - y * (H - 8)).toFixed(1);
      return `${i === 0 ? 'M' : 'L'}${px} ${py}`;
    }).join(' ');
    const area = `${line} L${W} ${H} L0 ${H} Z`;
    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="overflow:visible">
      <path d="${area}" fill="${color}" opacity="0.12" stroke="none"/>
      <path d="${line}" fill="none" stroke="${color}" stroke-width="1.4"
        stroke-linejoin="round" stroke-linecap="round" opacity="0.85"/>
    </svg>`;
  }

  function renderSpark(hourly) {
    const box = $('spark');
    if (!box) return;
    const buckets = new Array(24).fill(0);
    hourly.forEach((h) => {
      if (h.hour >= 0 && h.hour < 24) buckets[h.hour] += h.count;
    });
    const max = Math.max(1, ...buckets);
    const any = buckets.some((n) => n > 0);
    box.innerHTML = buckets.map((n) => {
      const h = Math.max(2, Math.round((n / max) * 38));
      const op = n > 0 ? 1 : (any ? 0.22 : 0.14);
      return `<i style="height:${h}px;opacity:${op}" title="${n} 次"></i>`;
    }).join('');
  }

  /* ───────── 群级已读跟踪 ─────────
     角标语义从「24h 退群数」改成「有我没看过的新事件」。
     原实现直接渲染 exits_24h，那是滚动统计值，点进群不会清零，
     看起来像未读角标却永远不消失。现在按 room_id 记录已读水位：
     点进群即清，来新事件再出现。 */

  function roomReadMap() {
    return state.roomRead || (state.roomRead = {});
  }

  function roomLastTs(roomId) {
    const r = state.rooms.find((x) => x.room_id === roomId);
    return (r && r.last_ts) || 0;
  }

  function roomUnread(room) {
    const last = (room && room.last_ts) || 0;
    const read = roomReadMap()[room.room_id] || 0;
    // 静音群不计角标（与后端 tier=muted 语义一致）
    if ((room.tier || 'normal') === 'muted') return 0;
    return last > read ? ((room.exits_24h || 1)) : 0;
  }

  function markRoomRead(roomId) {
    if (!roomId) return;
    roomReadMap()[roomId] = roomLastTs(roomId) || Date.now() / 1000;
    saveRoomRead({ room: roomId });
  }

  function markAllRoomsRead() {
    const m = roomReadMap();
    state.rooms.forEach((r) => { m[r.room_id] = r.last_ts || Date.now() / 1000; });
    saveRoomRead({ allRead: true });
  }

  // 已读水位存后端（config/ui_state.json），不写 localStorage：
  // QtWebEngine 的 Local Storage 是 LevelDB，跑久了会退化到「首次读取卡 5 秒」。
  function saveRoomRead(opts) {
    const q = opts && opts.allRead ? '?all_read=1'
      : (opts && opts.room ? '?room=' + encodeURIComponent(opts.room) : '');
    api('/api/ui-state' + q).catch(() => { /* 存不上不影响显示 */ });
  }

  async function loadRoomRead() {
    try {
      const d = await api('/api/ui-state');
      state.roomRead = (d && d.room_read) || {};
      state.lastSeen = Number((d && d.last_seen) || 0);
    } catch (e) {
      state.roomRead = {};
      state.lastSeen = 0;
    }
  }

  // ───────── 渲染：群列表 ─────────
  function renderRooms() {
    const box = $('roomList');
    $('roomsCount').textContent = state.rooms.length;
    // 首次加载 → 骨架
    if (state.loadingRooms) {
      box.innerHTML = Array.from({ length: 4 }, () =>
        `<div class="sk-room"><div class="sk-ava sm"></div>
           <div class="sk-main"><div class="sk-line w60"></div>
           <div class="sk-line w40"></div></div></div>`).join('');
      return;
    }
    if (!state.rooms.length) {
      box.innerHTML = `<div class="side-empty">
        <p>暂无监控中的群</p>
        <button class="btn-ghost" data-act="open-manage">选择监控群</button>
      </div>`;
      const b = box.querySelector('[data-act="open-manage"]');
      if (b) b.onclick = openManage;
      return;
    }
    // 排序：置顶的群排最前，其余保持原顺序
    let ordered = [...state.rooms].sort((a, b) => {
      const pa = state.pins.has(a.room_id) ? 0 : 1;
      const pb = state.pins.has(b.room_id) ? 0 : 1;
      return pa - pb;
    });

    // 侧栏搜索：按群名 / 群 ID / 占位名过滤
    const q = (state.roomQ || '').trim().toLowerCase();
    if (q) {
      ordered = ordered.filter((r) =>
        (r.room_name || '').toLowerCase().includes(q) ||
        (r.room_id || '').toLowerCase().includes(q) ||
        roomDisplayName(r.room_name, r.room_id).name.toLowerCase().includes(q));
      $('roomsCount').textContent = `${ordered.length}/${state.rooms.length}`;
    }

    // 只看今日有事件
    if (state.roomOnlyToday) {
      ordered = ordered.filter((r) => (r.exits_24h || 0) > 0);
    }

    const allActive = state.room === '';
    box.innerHTML =
      `<div class="room-item ${allActive ? 'active' : ''}" data-room=""
            role="listitem" aria-selected="${allActive ? 'true' : 'false'}"
            title="显示全部群聊的事件">
         <div class="room-ava ra-0">全</div>
         <div class="room-meta">
           <div class="room-name">全部群聊</div>
           <div class="room-sub">${state.rooms.length} 个群</div>
         </div>
       </div>` +
      ordered.map((r) => {
        const active = state.room === r.room_id ? 'active' : '';
        const isPinned = state.pins.has(r.room_id);
        const disp = roomDisplayName(r.room_name, r.room_id);
        const hashCode = (s) => {
          let h = 0;
          for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
          return h;
        };
        const colorCls = 'ra-' + (Math.abs(hashCode(disp.name || r.room_id)) % 6);
        // 角标 = 「这个群有我没看过的新事件」，不是单纯的 24h 退群数。
        // 早先直接显示 exits_24h：那是滚动统计值，点进群也不会清零，
        // 看起来像未读角标却永远不消失。现在用 roomRead 记录每群已读水位：
        // 只有最近事件比已读水位新时才显示，点进去即清，来新事件再出现。
        const badge = roomUnread(r)
          ? `<span class="badge-exit" title="有新事件 · 24h 退群 ${r.exits_24h}">${r.exits_24h}</span>`
          : '';
        const pinIcon = isPinned
          ? `<span class="pin-i"><svg viewBox="0 0 24 24"><path d="M12 17v5"/><path d="M9 3h6l-1 6 3 3v2H7v-2l3-3-1-6z"/></svg></span>`
          : '';
        const sub = disp.unnamed
          ? `未保存 · ${r.member_count || 0} 人`
          : `${r.member_count || 0} 人`;
        const pinCls = isPinned ? 'pinned' : '';
        // 已加载过的群头像直接内联 data-ok，重新渲染/切群时不再闪一下
        const roomOk = window.__avatarOk.has(r.room_id) ? ' data-ok="1"' : '';
        return `<div class="room-item ${active} ${pinCls}" data-room="${esc(r.room_id)}"
               role="listitem" aria-selected="${active ? 'true' : 'false'}"
               title="${esc(disp.name)}\n${esc(r.room_id)}（双击查看成员 · 右键更多）">
          <div class="room-ava ${colorCls}">${esc((disp.name || '群').slice(0, 1))}<img
            src="/api/avatar/${encodeURIComponent(r.room_id)}" data-id="${esc(r.room_id)}"${roomOk}
            data-base="/api/avatar/${encodeURIComponent(r.room_id)}"
            alt="" loading="lazy" onload="${AVATAR_ONLOAD}" onerror="${AVATAR_RETRY}"></div>
          <div class="room-meta">
            <div class="room-name">${pinIcon}${esc(disp.name)}</div>
            <div class="room-sub">${sub}</div>
          </div>
          <div class="room-right">
            <span class="room-time">${relTimeShort(r.last_ts)}</span>
            ${badge}
          </div>
        </div>`;
      }).join('');

    box.querySelectorAll('.room-item').forEach((el) => {
      el.onclick = () => {
        const rid = el.dataset.room;
        state.room = rid;
        state.offset = 0;
        // 点进某个群 = 该群已读；点「全部群聊」= 当前列表里的事件都算看过
        if (rid) markRoomRead(rid);
        else markAllRoomsRead();
        // 关键：不 renderRooms() 整表重建 —— 那会重画所有 <img>，新节点没有
        // data-ok，等 onload 才显，这一帧就露出首字母色块，看着像「头像没了
        // 又回来」。这里只切 .active + 原地更新角标，头像节点保留，浏览器走
        // 缓存（接口 Cache-Control 7 天）不重取，不闪。
        box.querySelectorAll('.room-item').forEach((item) => {
          const on = item.dataset.room === rid;
          item.classList.toggle('active', on);
          item.setAttribute('aria-selected', on ? 'true' : 'false');
          const r = state.rooms.find((x) => x.room_id === item.dataset.room);
          if (!r) return;
          let badge = item.querySelector('.badge-exit');
          if (roomUnread(r)) {
            if (!badge) {
              badge = document.createElement('span');
              badge.className = 'badge-exit';
              (item.querySelector('.room-right') || item).appendChild(badge);
            }
            badge.textContent = r.exits_24h || 0;
            badge.title = `有新事件 · 24h 退群 ${r.exits_24h || 0}`;
          } else if (badge) {
            badge.remove();
          }
        });
        updateFilterHint();
        loadEvents(true);
      };
      el.ondblclick = (e) => {
        e.stopPropagation();
        const rid = el.dataset.room;
        if (rid) openMembers(rid);
      };
      // 右键菜单
      el.oncontextmenu = (e) => {
        const rid = el.dataset.room;
        if (!rid) return;
        e.preventDefault();
        e.stopPropagation();
        showRoomMenu(e.clientX, e.clientY, rid);
      };
    });
  }

  /* ───────── 群列表右键菜单 ───────── */
  let roomMenuEl = null;
  // 「在群聊管理中定位」待处理的群：renderManagePage 是异步的，
  // 必须等它 paint 完再滚动/高亮，不能用固定延时去猜。
  let pendingLocate = null;

  function closeRoomMenu() {
    if (roomMenuEl) {
      roomMenuEl.remove();
      roomMenuEl = null;
    }
  }

  function showRoomMenu(x, y, roomId) {
    closeRoomMenu();
    const room = state.rooms.find((r) => r.room_id === roomId) || {};
    const disp = roomDisplayName(room.room_name, roomId);
    const isPinned = state.pins.has(roomId);
    const exits = room.exits_24h || 0;

    const items = [
      { act: 'pin', icon: 'pin',
        label: isPinned ? '取消置顶' : '置顶到列表顶部',
        hint: isPinned ? '' : '排最前' },
      { sep: true },
      { act: 'members', icon: 'users', label: '查看成员',
        hint: `${room.member_count || 0} 人` },
      { act: 'history', icon: 'list', label: '查看事件记录',
        hint: exits ? `24h 退群 ${exits}` : '' },
      { act: 'export', icon: 'download', label: '导出事件 CSV' },
      { sep: true },
      { act: 'copyName', icon: 'copy', label: '复制群名' },
      { act: 'copyId', icon: 'copy', label: '复制群 ID', hint: 'room_id' },
      { sep: true },
      { act: 'manage', icon: 'settings', label: '在群聊管理中定位' },
    ];

    const ICONS = {
      pin: '<path d="M12 17v5M9 10.8V4h6v6.8l3 3H6l3-3z"/>',
      bell: '<path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/>',
      bellOff: '<path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="m23 9-6 6M17 9l6 6"/>',
      users: '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>',
      list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
      download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/>',
      copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>',
      settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
    };

    const menu = document.createElement('div');
    menu.className = 'ctx-menu';
    menu.setAttribute('role', 'menu');
    menu.innerHTML = `
      <div class="ctx-head" title="${esc(roomId)}">
        <b>${esc(disp.name)}</b>
        <span>${room.member_count || 0} 人 · ${esc(roomId)}</span>
      </div>
      ${items.map((it) => (it.sep
        ? '<div class="ctx-sep"></div>'
        : `<button class="ctx-item ${it.act === 'pin' && isPinned ? 'on' : ''}"
                 data-act="${it.act}" role="menuitem">
             <svg viewBox="0 0 24 24">${ICONS[it.icon] || ''}</svg>
             <span class="ctx-label">${esc(it.label)}</span>
             ${it.hint ? `<span class="ctx-hint">${esc(it.hint)}</span>` : ''}
           </button>`)).join('')}`;

    document.body.appendChild(menu);
    // 贴边修正
    const r = menu.getBoundingClientRect();
    const left = Math.min(x, window.innerWidth - r.width - 8);
    const top = Math.min(y, window.innerHeight - r.height - 8);
    menu.style.left = `${Math.max(8, left)}px`;
    menu.style.top = `${Math.max(8, top)}px`;
    roomMenuEl = menu;

    const close = () => {
      closeRoomMenu();
      document.removeEventListener('mousedown', onDown, true);
      document.removeEventListener('keydown', onKey, true);
    };
    const onDown = (ev) => { if (!menu.contains(ev.target)) close(); };
    const onKey = (ev) => { if (ev.key === 'Escape') close(); };
    setTimeout(() => {
      document.addEventListener('mousedown', onDown, true);
      document.addEventListener('keydown', onKey, true);
    }, 0);

    menu.querySelectorAll('.ctx-item').forEach((btn) => {
      btn.onclick = () => {
        const act = btn.dataset.act;
        close();
        runRoomAction(act, roomId, disp.name);
      };
    });
  }

  /* ───────── 右键菜单动作 ───────── */

  function runRoomAction(act, roomId, roomName) {
    switch (act) {
      case 'members':
        openMembers(roomId);
        break;
      case 'pin':
        togglePin(roomId);
        break;
      case 'copyName':
        copyText(roomName).then((ok) =>
          toast(ok ? '已复制群名' : '复制失败', ok ? 'ok' : 'err'));
        break;
      case 'copyId':
        copyText(roomId).then((ok) =>
          toast(ok ? '已复制群 ID' : '复制失败', ok ? 'ok' : 'err'));
        break;
      case 'history':
        // 跳到事件记录页并按该群筛选
        evPage.q = roomName;
        evPage.action = '';
        evPage.range = 'all';
        switchPage('events');
        document.querySelectorAll('.nav-item').forEach((b) =>
          b.classList.toggle('active', b.dataset.page === 'events'));
        break;
      case 'export':
        withBusy(null, async () => {
          const params = new URLSearchParams();
          params.set('room', roomId);
          params.set('limit', '2000');
          const d = await api('/api/events?' + params.toString());
          const rows = d.events || [];
          if (!rows.length) { toast('该群没有事件可导出', 'err'); return; }
          const head = ['时间', '时间精度', '类型', '昵称', 'wxid', '微信号', '群名', '操作人', '来源'];
          const lines = [head.join(',')];
          rows.forEach((e) => {
            lines.push([
              fmtFull(e.ts), e.ts_exact === 0 ? '检测时间(非实际)' : '发生时间',
              LABEL[e.action] || e.action, e.name || '', e.wxid || '',
              e.alias || '', roomName, e.operator || '', SRC[e.source] || '',
            ].map((v) => `"${String(v).replace(/"/g, '""')}"`).join(','));
          });
          const blob = new Blob(['\ufeff' + lines.join('\r\n')],
            { type: 'text/csv;charset=utf-8' });
          const a = document.createElement('a');
          a.href = URL.createObjectURL(blob);
          a.download = `群聊守护-${roomName.replace(/[/\\:*?"<>|]/g, '_')}-${new Date().toISOString().slice(0, 10)}.csv`;
          document.body.appendChild(a);
          a.click();
          setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
          toast(`已导出 ${rows.length} 条`, 'ok');
        }, { errText: '导出失败' });
        break;
      case 'manage':
        // 定位到群聊管理里的这个群：不能靠 setTimeout 猜渲染时机 ——
        // renderManagePage 要先 await /api/discover（220 个群要扫好几秒），
        // 420ms 后 mpSearch 根本还不存在，搜索永远不生效。
        // 改为记下待定位的群，等页面真正 paint 完再去滚动 + 闪烁高亮。
        pendingLocate = roomId;
        switchPage('manage');
        document.querySelectorAll('.nav-item').forEach((b) =>
          b.classList.toggle('active', b.dataset.page === 'manage'));
        break;
      default:
        break;
    }
  }

  function relTimeShort(ts) {
    if (!ts) return '';
    const diff = Date.now() / 1000 - ts;
    if (diff < 60) return '刚刚';
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) {
      const d = new Date(ts * 1000);
      return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
    }
    const d = new Date(ts * 1000);
    const now = new Date();
    const y = new Date(now); y.setDate(now.getDate() - 1);
    if (d.toDateString() === y.toDateString()) return '昨天';
    return `${d.getMonth() + 1}/${d.getDate()}`;
  }

  async function togglePin(roomId) {
    try {
      const d = await api('/api/pins?toggle=' + encodeURIComponent(roomId));
      state.pins = new Set(d.pinned || []);
      renderRooms();
      toast(state.pins.has(roomId) ? '已置顶' : '已取消置顶', 'ok');
    } catch (e) {
      toast('置顶失败：' + e.message, 'err');
    }
  }

  async function loadPins() {
    try {
      const d = await api('/api/pins');
      state.pins = new Set(d.pinned || []);
    } catch (_) { /* 静默 */ }
  }

  // ───────── 渲染：事件 ─────────
  // 头像兜底重试。
  // 本地 head_image.db 只覆盖少数人，其余要靠后端从 wx.qlogo.cn 下载（约 97% 可下）。
  // 首次请求常常是空的 —— 后端刚把任务入队，还没下完。所以要多次重试：
  // 尽早放弃会导致「只有撤回有头像、退群没有」（撤回者本地通常有缓存）。
  // 失败到上限时不再 remove 节点，只标记 data-dead，避免后续渲染失去重试机会。
  const AVATAR_RETRY_DELAYS = [900, 1400, 2200, 3200, 4500, 6000];   // 共约 18 秒
  // 头像加载失败重试 + 破图消除。
  // img 默认透明（CSS opacity:0)，加载成功打 data-ok 才显出来；
  // 失败重试到上限后隐藏节点，下层只剩首字母色块 —— 不然浏览器会
  // 画一个原生破图图标，看着像坏了。保留节点的意义是：下次重新渲染
  // （比如后端把图下载好了）时还会再走一遍加载，而不是被永久删除。
  //
  // 额外维护一份「已成功加载」的头像 id 集合（state.avatarOk）。
  // 列表/事件重新渲染时，凡是已经在集合里的头像直接内联 data-ok="1"，
  // 配合 7 天的 Cache-Control（浏览器命中内存/磁盘缓存），新节点
  // 不再经历「透明 → onload → 显现」的过程，切群不再闪。
  const AVATAR_ONLOAD = `(function(img){img.dataset.ok='1';window.__avatarOk&&(window.__avatarOk.add(img.dataset.id||img.src));})(this)`;
  const AVATAR_RETRY = `(function(img){
    var n = +(img.dataset.try || 0);
    var delays = ${JSON.stringify([900, 1400, 2200, 3200, 4500, 6000])};
    if (n < delays.length) {
      img.dataset.try = String(n + 1);
      setTimeout(function(){
        img.src = img.dataset.base + (img.dataset.base.indexOf('?') < 0 ? '?' : '&') + 'r=' + Date.now();
      }, delays[n]);
    } else {
      img.dataset.dead = '1';
      img.style.display = 'none';
    }
  })(this)`;

  // 全局集合挂在 window，避免 IIFE 内闭包跨函数不便共享。
  window.__avatarOk = new Set();

  function avatarHTML(ev, cls) {
    const wxid = ev.wxid || '';
    const seed = (ev.name || wxid || '?');
    const initial = esc(seed.slice(0, 1));
    // 已加载成功的头像（在 __avatarOk 集合里）内联 data-ok=1，新节点
    // 直接可见，跳过「透明→onload」的闪烁。
    const knownOk = wxid && window.__avatarOk.has(wxid) ? ' data-ok="1"' : '';
    if (wxid) {
      return `<div class="${cls} has-img av-c${Math.abs(hashCode(seed)) % 6}">${initial}`
        + `<img src="/api/avatar/${encodeURIComponent(wxid)}" data-id="${esc(wxid)}"${knownOk}`
        + ` data-base="/api/avatar/${encodeURIComponent(wxid)}"`
        + ` alt="" loading="lazy" onload="${AVATAR_ONLOAD}" onerror="${AVATAR_RETRY}"></div>`;
    }
    return `<div class="${cls} av-c${Math.abs(hashCode(seed)) % 6}">${initial}</div>`;
  }

  function hashCode(s) {
    let h = 0;
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
    return h;
  }

  function aliasHTML(ev) {
    let out = '';
    if (ev.alias) {
      out += `<span class="alias" title="微信号（用户自己设置的，可搜索添加）">`
        + `微信号 ${esc(ev.alias)}</span>`;
    }
    const sex = Number(ev.sex) || 0;
    if (sex === 1) out += '<span class="sex male" title="性别：男">♂</span>';
    else if (sex === 2) out += '<span class="sex female" title="性别：女">♀</span>';
    return out;
  }

  // wxid 是微信内部唯一 ID（wxid_xxx），和「微信号」不是一个东西：
  //   · 微信号 = 用户自定义的 alias，可被别人搜索添加，2% 的人才有
  //   · wxid    = 系统分配的不可变 ID，几乎人人都有
  // 之前用 ev.resolved 判断，导致轮询事件（resolved=False）明明有 wxid 也显示「未绑定」。
  function wxidHTML(ev) {
    if (ev.wxid) {
      return `<span class="wxid-wrap" title="wxid（微信内部唯一 ID）">`
        + `<i class="wxid-tag">wxid</i>`
        + `<span class="wxid">${esc(ev.wxid)}</span></span>`;
    }
    return '<span class="wxid miss" title="该事件未拿到成员 wxid">wxid 未知</span>';
  }

  function itemHTML(ev, fresh) {
    const act = LABEL[ev.action] ? ev.action : 'unknown';
    const src = SRC[ev.source] || '';
    const op = ev.operator && ev.operator !== ev.name
      ? `<span class="sep">·</span><span>操作人 ${esc(ev.operator)}</span>` : '';
    const roomDisp = roomDisplayName(ev.room_name, ev.room_id);
    const recallLine = act === 'recall' && ev.raw
      ? `<div class="recall-orig">${esc(ev.raw)}</div>` : '';
    const key = `${ev.ts}|${ev.wxid || ev.name}|${ev.action}`;
    const sel = state.selected && state.selected.__key === key ? 'sel' : '';
    return `<div class="item ${fresh ? 'fresh' : ''} ${sel}" data-key="${esc(key)}"
      role="listitem" aria-selected="${sel ? 'true' : 'false'}"
      tabindex="-1">
      <div class="ico">${avatarHTML(ev, 'av-sq')}</div>
      <div class="item-main">
        <div class="line1">
          <span class="who">${esc(ev.name || '未知')}</span>
          <span class="tag ${act}">${evLabel(ev)}</span>
          ${aliasHTML(ev)}
        </div>
        <div class="line2">
          ${wxidHTML(ev)}
          <span class="sep">·</span>
          <span class="rm">${esc(roomDisp.name)}</span>
          ${op}
          ${src ? `<span class="sep">·</span><span class="src">${src}</span>` : ''}
        </div>
        ${recallLine}
      </div>
      <div class="item-time">
        <span class="t${ev.ts_exact === 0 ? ' approx' : ''}"
              ${ev.ts_exact === 0
                ? 'title="检测时间：成员列表比对发现的时刻，非实际退群时间"'
                : ''}>${ev.ts_exact === 0 ? '≈' : ''}${fmtTime(ev.ts)}</span>
        <span class="d">${fmtDate(ev.ts)}</span>
      </div>
      <span class="item-arrow"><svg viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"/></svg></span>
    </div>`;
  }

  // 按天分组 + 可折叠（天数一多时，历史收起，当天展开）
  function groupByDay(events) {
    const groups = [];
    let cur = null;
    events.forEach((ev) => {
      const key = dayKey(ev.ts);
      if (!cur || cur.key !== key) {
        cur = { key, label: dayLabel(ev.ts), events: [] };
        groups.push(cur);
      }
      cur.events.push(ev);
    });
    return groups;
  }

  function dayKey(ts) {
    const d = new Date(ts * 1000);
    return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
  }

  function dayLabel(ts) {
    const d = new Date(ts * 1000);
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const md = `${pad(d.getMonth() + 1)}/${pad(d.getDate())}`;
    const sameDay = d.toDateString() === now.toDateString();
    const y = new Date(now); y.setDate(now.getDate() - 1);
    if (sameDay) return `今天 ${md}`;
    if (d.toDateString() === y.toDateString()) return `昨天 ${md}`;
    const week = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][d.getDay()];
    const sameYear = d.getFullYear() === now.getFullYear();
    return sameYear ? `${md} ${week}` : `${d.getFullYear()}/${md}`;
  }

  // ───────── 骨架 ─────────
  function skeletonHTML(rows = 6) {
    const one = `<div class="sk">
      <div class="sk-ava"></div>
      <div class="sk-main">
        <div class="sk-line w40"></div>
        <div class="sk-line w64"></div>
      </div>
      <div class="sk-time"></div>
    </div>`;
    return `<div class="sk-wrap" aria-busy="true" aria-label="加载中">${one.repeat(rows)}</div>`;
  }

  // ───────── 空态（5 种，各带 CTA） ─────────
  function emptyStateHTML(kind) {
    const S = {
      'no-rooms': {
        icon: '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M19 8v6M22 11h-6"/>',
        title: '还没有监控中的群',
        desc: '选择要监控的微信群，成员变化会实时出现在这里',
        btn: '选择监控群',
        act: 'manage',
      },
      'wx-offline': {
        icon: '<path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z"/><path d="M12 8v4M12 16h.01"/>',
        title: '微信离线，无法读取会话数据',
        desc: '请确认微信已登录且未锁定，然后重试',
        btn: '重试连接',
        act: 'retry',
      },
      'svc-stopped': {
        icon: '<circle cx="12" cy="12" r="10"/><path d="M10 9v6M14 9v6"/>',
        title: '监听服务已停止',
        desc: '需要重启程序才能恢复监听；重启后会自动补报停机期间的变化',
        btn: '重新加载界面',
        act: 'reload',
      },
      'no-events': {
        icon: '<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/>',
        title: '监控运行中，暂无成员变化',
        desc: '有人退群、被踢或进群时会立刻出现在这里',
        btn: '立即检查一次',
        act: 'check',
      },
      'no-match': {
        icon: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
        title: '没有匹配的事件',
        desc: '当前筛选条件下没有结果',
        btn: '清除筛选条件',
        act: 'clear',
      },
    };
    const s = S[kind] || S['no-events'];
    return `<div class="empty" data-empty="${kind}">
      <svg viewBox="0 0 24 24">${s.icon}</svg>
      <p>${s.title}</p>
      <span>${s.desc}</span>
      <button class="btn-ghost empty-cta" data-act="${s.act}">${s.btn}</button>
    </div>`;
  }

  // 判定当前该显示哪种空态
  function emptyKind() {
    const st = state.status || {};
    const s = state.stats || {};
    if (state.q || state.action || state.room || state.range !== 'all') return 'no-match';
    if (st.running === false) return 'svc-stopped';
    if (st.login === false) return 'wx-offline';
    if ((s.rooms || 0) === 0) return 'no-rooms';
    return 'no-events';
  }

  function bindEmptyCTA(root) {
    root.querySelectorAll('.empty-cta').forEach((btn) => {
      btn.onclick = () => {
        const act = btn.dataset.act;
        if (act === 'manage') openManage();
        else if (act === 'retry') withBusy(btn, refreshAll, { errText: '重试失败' });
        else if (act === 'check') $('btnRefresh').click();
        else if (act === 'reload') location.reload();
        else if (act === 'clear') clearAllFilters();
      };
    });
  }

  function clearAllFilters() {
    state.q = '';
    state.action = '';
    state.room = '';
    state.range = 'all';
    const se = $('search'); if (se) se.value = '';
    const rs = $('rangeSel'); if (rs) rs.value = 'all';
    document.querySelectorAll('.tab').forEach((t) =>
      t.classList.toggle('active', t.dataset.action === ''));
    renderRooms();
    updateFilterHint();
    loadEvents(true);
  }

  function renderStream() {
    const box = $('stream');

    // 1) 加载中 → 骨架
    if (state.loading) {
      box.innerHTML = skeletonHTML(6);
      $('loadMoreWrap').hidden = true;
      return;
    }
    // 2) 加载失败 → 错误态 + 重试
    if (state.listError) {
      box.innerHTML = `<div class="empty" data-empty="error">
        <svg viewBox="0 0 24 24"><path d="m21.7 18-8-14a2 2 0 0 0-3.4 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3z"/><path d="M12 9v4M12 17h.01"/></svg>
        <p>事件加载失败</p>
        <span>${esc(state.listError)}</span>
        <button class="btn-ghost empty-cta" data-act="retry-list">重试</button>
      </div>`;
      const b = box.querySelector('[data-act="retry-list"]');
      if (b) b.onclick = () => withBusy(b, () => loadEvents(true), { errText: '重试失败' });
      $('loadMoreWrap').hidden = true;
      return;
    }
    // 3) 空 → 细分空态
    if (!state.events.length) {
      box.innerHTML = emptyStateHTML(emptyKind());
      bindEmptyCTA(box);
      $('loadMoreWrap').hidden = true;
      return;
    }
    // 4) 正常渲染
    const groups = groupByDay(state.events);
    box.innerHTML = groups.map((g) => dayGroupHTML(g.key, g.label, g.events)).join('');
    bindDayToggles(box);
    bindItemClick(box);
    $('loadMoreWrap').hidden = state.events.length >= state.total;
    // 列表头显示结果条数（有筛选时）
    const lc = $('listCount');
    if (lc) {
      const filtered = state.q || state.action || state.room || state.range !== 'all';
      if (filtered) {
        lc.hidden = false;
        lc.textContent = `${state.total} 条结果`;
      } else {
        lc.hidden = true;
      }
    }
    // 渲染后同步滚动按钮状态（列表高度变了，阈值判断要重算）
    requestAnimationFrame(() => updateScrollButtons());
  }

  // 事件行点击 → 选中 + 右侧详情
  function bindItemClick(root) {
    root.querySelectorAll('.item').forEach((el) => {
      el.onclick = () => {
        const key = el.dataset.key;
        const ev = state.events.find((e) =>
          `${e.ts}|${e.wxid || e.name}|${e.action}` === key);
        if (!ev) return;
        selectEvent(ev);
      };
    });
  }

  function selectEvent(ev, opts = {}) {
    state.selected = Object.assign({}, ev, {
      __key: `${ev.ts}|${ev.wxid || ev.name}|${ev.action}`,
    });
    // 高亮当前行（不重绘整个列表）
    const box = $('stream');
    box.querySelectorAll('.item').forEach((el) => {
      const on = el.dataset.key === state.selected.__key;
      el.classList.toggle('sel', on);
      el.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    // 键盘移动时同步索引（鼠标点击时重置）
    if (!opts.keepFocus) {
      const items = Array.from(box.querySelectorAll('.item'));
      state.focusIndex = items.findIndex((el) => el.dataset.key === state.selected.__key);
    }
    // 切换瞬间做一次弱化过渡，避免闪白
    const scroller = document.querySelector('.dt-scroll');
    if (scroller && scroller.scrollTop > 0) scroller.scrollTop = 0;
    renderDetail();
    // 窄屏：详情是浮层抽屉，选中即打开
    if (window.matchMedia('(max-width: 980px)').matches) {
      document.body.classList.add('detail-open');
    }
  }

  // ───────── 渲染：详情面板 ─────────
  // 群主信息：补报/轮询的被踢事件拿不到操作人，只能给出「本群群主」作参考。
  // 按群缓存，一次请求够用；失败就当没有，不重试、不干扰界面。
  async function ensureRoomOwner(roomId) {
    if (!roomId) return null;
    state.roomOwners = state.roomOwners || {};
    if (roomId in state.roomOwners) return state.roomOwners[roomId];
    state.roomOwners[roomId] = null;          // 占位，避免并发重复请求
    try {
      const r = await api('/api/room-owner?room_id=' + encodeURIComponent(roomId));
      state.roomOwners[roomId] = r && r.name ? r : null;
    } catch (_) {
      state.roomOwners[roomId] = null;
    }
    return state.roomOwners[roomId];
  }

  function renderDetail() {
    const ev = state.selected;
    const emptyEl = $('detailEmpty');
    const bodyEl = $('detailBody');
    if (!emptyEl || !bodyEl) return;

    if (!ev) {
      emptyEl.hidden = false;
      bodyEl.hidden = true;
      document.body.classList.remove('detail-open');
      return;
    }
    emptyEl.hidden = true;
    bodyEl.hidden = false;

    // 被踢/自己退群且没有操作人：补报来源拿不到，补一次群主信息再重绘
    if ((ev.action === 'kick' || ev.action === 'self_leave') && !ev.operator
        && !(state.roomOwners && state.roomOwners[ev.room_id])) {
      ensureRoomOwner(ev.room_id).then((o) => {
        if (o && state.selected === ev) renderDetail();
      });
    }

    // 头像
    // 注意：这里只能看 ev.wxid，**不能**再要求 ev.head_md5。
    // head_md5 表示「微信本地已缓存头像」，只有好友/有互动的人才有；
    // 退群、被踢的陌生人几乎都是空的。早先加了 head_md5 判断，导致
    // 「只有撤回有头像，退群没有」—— 因为撤回者往往有本地缓存。
    // 缺本地图时 /api/avatar 会从 wx.qlogo.cn 下载（约 97% 可下）。
    const ava = $('dtAva');
    const seed = ev.name || ev.wxid || '?';
    const h = (() => { let x = 0; for (let i = 0; i < seed.length; i++) x = (x * 31 + seed.charCodeAt(i)) | 0; return Math.abs(x); })();
    ava.className = 'dt-ava av-c' + (h % 6);
    if (ev.wxid) {
      ava.innerHTML = `${esc(seed.slice(0, 1))}`
        + `<img src="/api/avatar/${encodeURIComponent(ev.wxid)}"`
        + ` data-base="/api/avatar/${encodeURIComponent(ev.wxid)}"`
        + ` alt="" onload="${AVATAR_ONLOAD}" onerror="${AVATAR_RETRY}">`;
    } else {
      ava.textContent = seed.slice(0, 1);
    }

    $('dtName').textContent = ev.name || '未知';
    const wxEl = $('dtWxidText');
    if (wxEl) wxEl.textContent = ev.wxid || '未知';
    const wxBtn = $('dtWxid');
    if (wxBtn) {
      wxBtn.disabled = !ev.wxid;
      wxBtn.title = ev.wxid ? '点击复制 wxid' : '该事件未拿到 wxid';
      wxBtn.onclick = async () => {
        if (!ev.wxid) return;
        const ok = await copyText(ev.wxid);
        toast(ok ? '已复制 wxid' : '复制失败，请手动选择', ok ? 'ok' : 'err');
      };
    }

    const act = LABEL[ev.action] ? ev.action : 'unknown';
    const roomDisp = roomDisplayName(ev.room_name, ev.room_id);
    const fields = [];
    fields.push(['tag', '事件类型',
      `<span class="tag ${act}">${evLabel(ev)}</span>`]);
    fields.push(['users', '所属群聊', esc(roomDisp.name)]);
    if (ev.alias) fields.push(['at', '微信号', `<code>${esc(ev.alias)}</code>`]);
    else fields.push(['at', '微信号', '<span style="color:var(--text-3)">未获取到</span>']);
    fields.push(['user', 'wxid',
      ev.wxid
        ? `<code>${esc(ev.wxid)}</code>`
        : '<span style="color:var(--text-3)">未知</span>']);
    const sex = Number(ev.sex) || 0;
    if (sex) {
      fields.push(['user', '性别',
        sex === 1 ? '<span style="color:var(--blue-lt)">男 ♂</span>'
                  : '<span style="color:#f472b6">女 ♀</span>']);
    }
    // 操作人：三种情况要分开说，别让空白看起来像「没人操作」
    //   1) 有 operator        → 系统消息里的真实操作人
    //   2) 主动退群且无 operator → 本来就没人操作，写明「无」
    //   3) 补报/轮询的被踢事件  → 微信没存这条消息，操作人不可知，
    //      只把「本群群主」作为候选参考列出来（不能冒充事实）
    const noOp = !ev.operator || ev.operator === ev.name;
    if (!noOp) {
      fields.push(['user', '操作人', esc(ev.operator)]);
    } else if (act === 'leave') {
      fields.push(['user', '操作人',
        '<span style="color:var(--text-3)">— 主动退群，无操作人</span>']);
    } else if (act === 'kick' || act === 'self_leave') {
      const owner = state.roomOwners && state.roomOwners[ev.room_id];
      const hint = owner && owner.name
        ? `；本群群主：<b>${esc(owner.name)}</b>（可能是操作人）`
        : '；群主信息未获取到';
      fields.push(['user', '操作人',
        `<span style="color:var(--text-3)">未知${ev.ts_exact === 0
          ? '（补报/轮询无法获取，微信未保存该消息）' : ''}${hint}</span>`]);
    }
    const approx = ev.ts_exact === 0;
    fields.push(['clock', approx ? '检测时间' : '发生时间',
      `<span class="num${approx ? ' approx' : ''}">${approx ? '≈' : ''}${fmtFull(ev.ts)}</span>`
      + (approx
        ? '<span class="ts-note">成员列表比对发现，实际发生时间不可知</span>'
        : '')]);
    if (SRC[ev.source]) fields.push(['zap', '来源', esc(SRC[ev.source])]);
    // 退出方式旁证（如「退出前 4 分钟还在发言，疑似被移出」）：
    // 有就显示，没有就不显示；绝不写成结论
    if (ev.note) fields.push(['zap', '线索', esc(ev.note)]);

    const ICONS = {
      tag: '<path d="M20.6 13.4 12 22 2 12V2h10l8.6 8.6a2 2 0 0 1 0 2.8z"/><circle cx="7" cy="7" r="1.2"/>',
      users: '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>',
      at: '<circle cx="12" cy="12" r="4"/><path d="M16 8v5a3 3 0 0 0 6 0v-1a10 10 0 1 0-3.9 7.9"/>',
      user: '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
      clock: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
      zap: '<path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z"/>',
    };
    $('dtFields').innerHTML = fields.map(([ico, label, val]) =>
      `<div class="dt-field">
         <span class="f-ico"><svg viewBox="0 0 24 24">${ICONS[ico] || ''}</svg></span>
         <span class="f-label">${label}</span>
         <span class="f-val">${val}</span>
       </div>`).join('');

    // 事件描述（基于真实字段拼，不编造）
    const desc = buildDesc(ev, act, roomDisp.name);
    $('dtDesc').textContent = desc;

    // 群聊信息
    const room = state.rooms.find((r) => r.room_id === ev.room_id);
    $('dtRoom').textContent = roomDisp.name;
    $('dtRoomMeta').textContent = room
      ? `${room.member_count || 0} 人`
      : '成员数未知';
    // 群头像（small_head_url / mmcrhead），缺图时回落到图标
    const ico = $('dtRoomIco');
    if (ico && ev.room_id) {
      ico.innerHTML = `<img src="/api/avatar/${encodeURIComponent(ev.room_id)}"`
        + ` data-base="/api/avatar/${encodeURIComponent(ev.room_id)}"`
        + ` alt="" loading="lazy" onload="${AVATAR_ONLOAD}" onerror="${AVATAR_RETRY}">`;
    }

    // 该成员相关事件历史（从已加载事件里找，真实数据）
    const same = state.events.filter((e) =>
      (ev.wxid && e.wxid === ev.wxid) || (!ev.wxid && e.name === ev.name && e.action === ev.action));
    const hist = same.slice(0, 8);
    $('dtHistN').textContent = String(same.length);
    $('dtHist').innerHTML = hist.length
      ? hist.map((e) => {
          const a = LABEL[e.action] ? e.action : 'unknown';
          return `<div class="hrow">
            <span class="hd" style="background:${ACCENT[a] || 'var(--text-3)'}"></span>
            <span class="hn">${esc(LABEL[a] || a)} · ${esc(roomDisplayName(e.room_name, e.room_id).name)}</span>
            <span class="ht">${fmtShort(e.ts)}</span>
          </div>`;
        }).join('')
      : '<div style="font-size:11px;color:var(--text-3);padding:4px 0">暂无其他记录</div>';
  }

  function buildDesc(ev, act, roomName) {
    const who = ev.name || '该成员';
    const label = LABEL[act] || '发生变更';
    if (act === 'recall') {
      return `${who} 在「${roomName}」撤回了一条消息${ev.raw ? '，原文已捕获' : ''}。`;
    }
    if (act === 'join') return `${who} 加入了「${roomName}」。`;
    if (act === 'kick') return `${who} 被移出「${roomName}」${ev.operator ? `（操作人：${ev.operator}）` : ''}。`;
    if (act === 'leave') {
      // 补报/轮询来的退群无法区分主动还是被移出（微信不存那条消息），
      // 有旁证（note）就带上，措辞保持「可能」
      if (ev.ts_exact === 0) {
        return `${who} 退出了「${roomName}」（可能被移出）`
          + `${ev.note ? `，${ev.note}` : ''}。`;
      }
      return `${who} 主动退出了「${roomName}」。`;
    }
    if (act === 'self_leave') return `监控账号已被退出「${roomName}」。`;
    return `${who} 在「${roomName}」发生${label}。`;
  }

  function fmtFull(ts) {
    const d = new Date(ts * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} `
      + `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  function fmtShort(ts) {
    const d = new Date(ts * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function renderEvents(reset) {
    if (reset) renderStream();
  }

  // 生成「一个日期组」的 DOM 片段（供增量插入复用）
  function dayGroupHTML(key, label, events) {
    const folded = state.collapsed.has(key);
    const exits = events.filter((e) =>
      ['leave', 'kick', 'self_leave'].includes(e.action)).length;
    return `<div class="day-group" data-day="${esc(key)}">
      <button class="day-sep" data-toggle="${esc(key)}">
        <svg class="chev ${folded ? 'folded' : ''}" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg>
        <span class="day-t">${esc(label)}</span>
        <span class="day-line"></span>
        <span class="day-n">${events.length} 条${exits ? ` · 退群 ${exits}` : ''}</span>
      </button>
      <div class="day-body" ${folded ? 'hidden' : ''}>
        ${events.map((e) => itemHTML(e, false)).join('')}
      </div>
    </div>`;
  }

  // 重新绑定某容器内所有日期头的点击
  function bindDayToggles(root) {
    root.querySelectorAll('[data-toggle]').forEach((btn) => {
      if (btn.dataset.bound) return;
      btn.dataset.bound = '1';
      btn.onclick = () => {
        const k = btn.dataset.toggle;
        const body = btn.nextElementSibling;
        const chev = btn.querySelector('.chev');
        if (!body) return;
        if (body.hidden) {
          body.hidden = false;
          state.collapsed.delete(k);
          state.userExpanded.add(k);     // 记住：用户主动展开的，刷新后仍展开
          if (chev) chev.classList.remove('folded');
        } else {
          body.hidden = true;
          state.collapsed.add(k);
          state.userExpanded.delete(k);
          if (chev) chev.classList.add('folded');
        }
      };
    });
  }

  function prependEvent(ev) {
    const key = `${ev.ts}|${ev.wxid || ev.name}|${ev.action}`;
    if (state.seen.has(key)) return;
    state.seen.add(key);
    state.events.unshift(ev);
    state.total += 1;

    const box = $('stream');
    const dayK = dayKey(ev.ts);
    const label = dayLabel(ev.ts);

    // 空态时直接全量渲染
    if (!box.querySelector('.day-group')) {
      renderStream();
      $('loadMoreWrap').hidden = state.events.length >= state.total;
      return;
    }

    // 新事件属于「今天」：确保展开，并只在该组顶部插一行（不动其他组、不跳滚动）
    state.collapsed.delete(dayK);
    const groups = box.querySelectorAll('.day-group');
    let target = null;
    groups.forEach((g) => { if (g.dataset.day === dayK) target = g; });

    const atTop = box.scrollTop < 40;

    if (target) {
      const body = target.querySelector('.day-body');
      const sep = target.querySelector('.day-sep');
      const chev = sep ? sep.querySelector('.chev') : null;
      if (body) {
        body.hidden = false;
        body.insertAdjacentHTML('afterbegin', itemHTML(ev, true));
        // 更新该组计数
        const n = body.querySelectorAll('.item').length;
        const exits = body.querySelectorAll('.item .tag.leave, .item .tag.kick, '
          + '.item .tag.self_leave').length;
        const cnt = sep ? sep.querySelector('.day-n') : null;
        if (cnt) cnt.textContent = `${n} 条${exits ? ` · 退群 ${exits}` : ''}`;
        if (chev) chev.classList.remove('folded');
        const first = body.querySelector('.item');
        if (first) setTimeout(() => first.classList.remove('fresh'), 1800);
      }
    } else {
      // 新的一天（跨零点）：在最前面插入新组
      box.insertAdjacentHTML('afterbegin', dayGroupHTML(dayK, label, [ev]));
      const firstGroup = box.querySelector('.day-group');
      if (firstGroup) {
        bindDayToggles(firstGroup);
        const first = firstGroup.querySelector('.item');
        if (first) setTimeout(() => first.classList.remove('fresh'), 1800);
      }
    }

    // 只有用户本来就在顶部时才跟随滚动，避免打断阅读历史
    if (atTop) {
      box.scrollTop = 0;
    } else {
      // 不在顶部：累计未读浮标，提示有新事件
      state.newPending = (state.newPending || 0) + 1;
      showNewPill();
    }
    $('loadMoreWrap').hidden = state.events.length >= state.total;
  }

  // ───────── 滚动体验 ─────────
  function scrollKey() {
    return `${state.room || 'all'}|${state.action || 'all'}|${state.range || 'all'}|${state.q || ''}`;
  }

  function saveScrollPos() {
    const box = $('stream');
    if (!box) return;
    if (!state.scrollMemo) state.scrollMemo = new Map();
    state.scrollMemo.set(scrollKey(), box.scrollTop);
  }

  function restoreScrollPos() {
    const box = $('stream');
    if (!box) return;
    const v = (state.scrollMemo && state.scrollMemo.get(scrollKey())) || 0;
    if (v > 0) box.scrollTop = v;
  }

  function showNewPill() {
    const pill = $('newPill');
    const n = $('newPillN');
    if (!pill || !n) return;
    const cnt = state.newPending || 0;
    if (cnt <= 0) { pill.hidden = true; return; }
    n.textContent = String(cnt);
    pill.hidden = false;
  }

  function hideNewPill() {
    state.newPending = 0;
    const pill = $('newPill');
    if (pill) pill.hidden = true;
  }

  function updateScrollButtons() {
    const box = $('stream');
    const toTop = $('toTop');
    if (!box || !toTop) return;
    // 滚过约 0.8 屏（且至少 240px）才出现；阈值过大会导致短列表永不显示
    const threshold = Math.max(240, box.clientHeight * 0.8);
    toTop.hidden = box.scrollTop < threshold;
    // 回到顶部时清掉新事件浮标
    if (box.scrollTop < 40) hideNewPill();
  }

  // ───────── 数据加载 ─────────
  function matchesFilter(ev) {
    if (state.room && ev.room_id !== state.room) return false;
    if (state.action && ev.action !== state.action) return false;
    if (state.q) {
      const q = state.q.toLowerCase();
      const hay = `${ev.name || ''} ${ev.wxid || ''} ${ev.room_name || ''} ${ev.raw || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  }

  async function loadEvents(reset = false) {
    if (reset) state.offset = 0;
    const params = new URLSearchParams();
    if (state.room) params.set('room', state.room);
    if (state.action) params.set('action', state.action);
    if (state.q) params.set('q', state.q);
    if (state.range && state.range !== 'all') params.set('range', state.range);
    params.set('limit', PAGE);
    params.set('offset', state.offset);

    // 首屏/切换筛选时显示骨架（加载更多不显示，避免抖动）
    if (reset) {
      state.loading = true;
      state.listError = null;
      renderStream();
    }

    try {
      const data = await api('/api/events?' + params.toString());
      state.total = data.total;
      state.listError = null;
      state.loading = false;
      if (reset) {
        state.events = data.events;
        state.seen = new Set(data.events.map((e) =>
          `${e.ts}|${e.wxid || e.name}|${e.action}`));
        // 默认折叠「今天」以外的历史组（天数一多时首屏只看当天）
        // 但保留用户手动展开过的组，避免刷新/切页后又被折叠回去
        const prevCollapsed = new Set(state.collapsed);
        state.collapsed = new Set();
        const todayKey = dayKey(Date.now() / 1000);
        const groups = groupByDay(state.events);
        const hasToday = groups.some((g) => g.key === todayKey);
        groups.forEach((g) => {
          if (state.userExpanded.has(g.key)) return;      // 用户展开过的 → 保持展开
          const keepOpen = hasToday ? g.key === todayKey : g === groups[0];
          if (!keepOpen && state.range !== 'today') state.collapsed.add(g.key);
        });
        void prevCollapsed;
        renderStream();
        // 恢复该筛选组合上次的滚动位置
        requestAnimationFrame(() => { restoreScrollPos(); updateScrollButtons(); });
      } else {
        // 加载更早：增量 append，不重绘已有内容（保滚动位置）
        const prevLen = state.events.length;
        const incoming = data.events;
        state.events = state.events.concat(incoming);
        state.offset = state.events.length;
        const box = $('stream');
        // 按天归组，只追加「新出现的日期组」或「追加到最后一个同组」
        const lastGroup = box.querySelector('.day-group:last-child');
        const lastKey = lastGroup ? lastGroup.dataset.day : null;
        let bufKey = lastKey, bufEvents = [];
        const flush = () => {
          if (!bufEvents.length) return;
          if (bufKey === lastKey && lastGroup) {
            const body = lastGroup.querySelector('.day-body');
            if (body) {
              body.insertAdjacentHTML('beforeend',
                bufEvents.map((e) => itemHTML(e, false)).join(''));
              const n = body.querySelectorAll('.item').length;
              const cnt = lastGroup.querySelector('.day-n');
              if (cnt) cnt.textContent = `${n} 条`;
            }
          } else {
            box.insertAdjacentHTML('beforeend',
              dayGroupHTML(bufKey, bufEvents[0] ? dayLabel(bufEvents[0].ts) : bufKey,
                bufEvents));
            const g = box.querySelector('.day-group:last-child');
            if (g) bindDayToggles(g);
          }
          bufEvents = [];
        };
        incoming.forEach((e) => {
          const k = dayKey(e.ts);
          if (k !== bufKey) { flush(); bufKey = k; }
          bufEvents.push(e);
        });
        flush();
        if (state.events.length >= state.total) $('loadMoreWrap').hidden = true;
        // prevLen 仅用于调试可追溯
        void prevLen;
      }
    } catch (e) {
      state.loading = false;
      if (reset) {
        // 首屏失败 → 列表区显示错误态 + 重试（比只弹 toast 更可恢复）
        state.listError = e.message || '请求失败';
        renderStream();
      } else {
        toast('加载更早失败：' + e.message, 'err');
      }
    }
  }

  // 趋势图（天数一多：用图形代替长列表）
  async function loadTrend() {
    try {
      const params = new URLSearchParams();
      params.set('days', String(state.trendDays));
      if (state.room) params.set('room', state.room);
      const d = await api('/api/trend?' + params.toString());
      state.trend = d.days || [];
      renderTrend();
    } catch (_) { /* 静默 */ }
  }

  function renderTrend() {
    const box = $('spark');
    if (!box) return;
    const days = state.trend;
    if (!days.length) { box.innerHTML = ''; return; }
    const max = Math.max(1, ...days.map((d) => d.exit || 0));
    box.innerHTML = days.map((d) => {
      const h = Math.max(2, Math.round(((d.exit || 0) / max) * 38));
      const op = d.exit > 0 ? 1 : 0.22;
      return `<i style="height:${h}px;opacity:${op}" title="${d.day}：退群 ${d.exit} / 事件 ${d.total}"></i>`;
    }).join('');
    // 数字位保持「今日退群」口径（由 renderStats 写入），这里不覆盖
  }

  async function loadRooms() {
    try {
      const next = await api('/api/rooms');
      // 220 群全量重绘代价大（每次事件后都会拉一次），数据没变就跳过
      const sig = JSON.stringify(next.map((r) =>
        [r.room_id, r.room_name, r.member_count, r.exits_24h]));
      const changed = sig !== state.roomsSig;
      state.rooms = next;
      state.roomsSig = sig;
      state.loadingRooms = false;
      if (changed || !document.querySelector('#roomList .room-item')) {
        renderRooms();
      }
      // 通知中心的「需要关注」用的是 rooms.exits_24h，群数据变了要跟着重画
      if (changed && state.page === 'notify') renderNotifyPage();
    } catch (e) {
      state.loadingRooms = false;
      renderRooms();
    }
  }

  async function loadStatus() {
    try {
      const s = await api('/api/status');
      state.status = s;
      state.stats = s.stats || {};
      state.demo = !!s.demo;
      state.notifyEnabled = !!s.notify_enabled;
      state.error = s.error;
      // 跟随系统：状态里带着 Windows 当前主题，变了就跟着换；
      // 主题偏好也以状态为准（config.yaml 是唯一事实来源）
      applyThemeFromStatus(s);
      if (themePref() === 'system') applyTheme('system', false);
      // 通知中心是纯统计页：状态一刷新就重画，否则数字永远停在进页面那一刻
      // （loadStatus 每 30 秒一次、每条事件后 1.2 秒合并一次）
      if (state.page === 'notify') renderNotifyPage();
      if (state.page === 'account') renderAccountPage();

      renderStats();

      const running = !!s.running;
      const login = !!s.login;
      const ok = running && login;

      // 顶部：微信连接状态
      const wx = s.wx || {};
      const nick = wx.nickname || wx.wxid || '未连接';
      $('wxNick').textContent = nick;
      $('wxChip').title = login
        ? `当前登录：${nick}${wx.wxid ? ' (' + wx.wxid + ')' : ''}${wx.version ? ' · 微信 ' + wx.version : ''}`
        : '微信未连接';

      const loginPill = $('loginPill');
      const loginDot = $('loginDot');
      const loginText = $('loginText');
      if (login) {
        loginPill.className = 'pill';
        loginDot.className = 'dot ok';
        loginText.textContent = '已连接';
      } else if (running) {
        loginPill.className = 'pill err';
        loginDot.className = 'dot err';
        loginText.textContent = '微信离线';
      } else {
        loginPill.className = 'pill off';
        loginDot.className = 'dot';
        loginText.textContent = '未连接';
      }

      // 顶部：监听服务状态
      const svcPill = $('svcPill');
      const svcText = $('svcText');
      if (running) {
        svcPill.className = 'pill';
        svcText.textContent = '运行中';
      } else {
        svcPill.className = 'pill off';
        svcText.textContent = '已停止';
      }

      // 开关状态
      const bn = $('btnNotify');
      bn.className = 'switch' + (state.notifyEnabled ? ' on' : '');
      bn.setAttribute('aria-checked', String(state.notifyEnabled));
      state.recallMonitoring = s.recall_monitoring !== false;
      const br = $('btnRecall');
      br.className = 'switch' + (state.recallMonitoring ? ' on' : '');
      br.setAttribute('aria-checked', String(state.recallMonitoring));
      state.autostart = !!s.autostart;

      // 底部状态栏：运行时长 + 最近同步
      const sbDot = $('sbDot');
      const sbText = $('sbText');
      if (running) {
        sbDot.className = 'dot ok';
        sbText.textContent = `监听服务运行中 · 已运行 ${fmtUptime(s.uptime)}`;
      } else {
        sbDot.className = 'dot err';
        sbText.textContent = '监听服务已停止';
      }
      const lastSync = s.last_poll_at || (s.stats && s.stats.last_event_ts) || 0;
      $('sbSync').textContent = lastSync ? relTime(lastSync) || '刚刚' : '—';

      // 未读角标：真实未读 = 今日事件中 ts > lastSeenTs 的部分
      const todayN = (s.stats && s.stats.today_all) || 0;
      const lastSeen = Number(state.lastSeen || 0);
      const lastEvent = (s.stats && s.stats.last_event_ts) || 0;
      // 今日有事件且最近一条比已读时间新 → 视为有未读
      const unread = (todayN > 0 && lastEvent > lastSeen) ? todayN : 0;
      state.unread = unread;
      const nb = $('navNotifyBadge');
      if (nb) {
        if (unread > 0) {
          nb.hidden = false;
          nb.textContent = unread > 99 ? '99+' : unread;
        } else {
          nb.hidden = true;
        }
      }
      // 窗口标题带未读（任务栏/Alt+Tab 可辨）
      document.title = unread > 0 ? `(${unread}) 群聊守护` : '群聊守护';

      // 演示 / 错误 banner
      const banner = $('banner');
      if (s.error) {
        banner.hidden = false;
        banner.innerHTML = `<svg viewBox="0 0 24 24" style="width:14px;height:14px"><path d="m21.7 18-8-14a2 2 0 0 0-3.4 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3z"/><path d="M12 9v4M12 17h.01"/></svg>
          ${esc(s.error)}`;
      } else {
        banner.hidden = true;
      }
    } catch (e) {
      state.statusError = e.message || '后端无响应';
      state.status = Object.assign({}, state.status, { running: false, login: false });
      $('loginPill').className = 'pill err';
      $('loginText').textContent = '后端无响应';
      $('svcPill').className = 'pill off';
      $('svcText').textContent = '未知';
      $('sbDot').className = 'dot err';
      $('sbText').textContent = '后端无响应';
    }
  }

  function fmtUptime(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (d) return `${d} 天 ${h} 小时 ${m} 分钟`;
    if (h) return `${h} 小时 ${m} 分钟`;
    if (m) return `${m} 分钟`;
    return `${s} 秒`;
  }

  async function refreshAll() {
    await Promise.all([loadStatus(), loadRooms()]);
  }

  // ───────── SSE（含断线自动重连） ─────────
  let es = null;
  let statsTimer = null;
  let roomsTimer = null;
  let sseTimer = null;

  function connectStream() {
    if (es) { try { es.close(); } catch (_) {} es = null; }
    es = new EventSource('/api/stream');

    es.onopen = () => {
      const wasDown = state.sseDown;
      state.sseDown = false;
      state.sseRetry = 0;
      const d = $('loginDot');
      if (d) d.className = 'dot ok';
      const lt = $('loginText');
      if (lt && !state.statusError) lt.textContent = '已连接';
      if (wasDown) toast('实时连接已恢复', 'ok');
      updateSseHint();
    };

    window.__wxEmit = function (payload) {
      if (payload.kind !== 'event') return;
      handleIncomingEvent(payload.event);
    };

    // 批量推送（Qt 端把多条事件合并成一次 IPC，避免密集事件时刷爆主线程）
    window.__wxEmitBatch = function (arr) {
      if (!Array.isArray(arr)) return;
      arr.forEach((p) => { if (p && p.kind === 'event') handleIncomingEvent(p.event); });
    };

    es.onmessage = (msg) => {
      let payload;
      try { payload = JSON.parse(msg.data); } catch (_) { return; }
      window.__wxEmit(payload);
    };

    es.onerror = () => {
      state.sseDown = true;
      const d = $('loginDot');
      if (d) d.className = 'dot err';
      const lt = $('loginText');
      if (lt) lt.textContent = '实时连接断开';
      updateSseHint();
      scheduleReconnect();
    };
  }

  // 事件到达的统一入口：先插列表，再按不同频率刷新统计
  function handleIncomingEvent(ev) {
    if (!ev) return;
    if (matchesFilter(ev)) prependEvent(ev);

    // 统计：1.2s 合并一次（必须有，数字要跟着动）
    if (!statsTimer) {
      statsTimer = setTimeout(() => {
        statsTimer = null;
        loadStatus();
      }, 1200);
    }
    // 群列表 / 趋势：降到 10s 一次（220 群重绘代价大，没必要跟每条事件同步）
    if (!roomsTimer) {
      roomsTimer = setTimeout(() => {
        roomsTimer = null;
        loadRooms();
        loadTrend();
      }, 10000);
    }
  }

  // 指数退避重连：1s → 2s → 4s → 最多 10s
  function scheduleReconnect() {
    if (NOSSE) return;                 // 轮询模式不需要
    if (sseTimer) return;
    const delay = Math.min(10000, 1000 * Math.pow(2, state.sseRetry));
    state.sseRetry += 1;
    sseTimer = setTimeout(() => {
      sseTimer = null;
      if (!state.sseDown) return;
      connectStream();
    }, delay);
  }

  function updateSseHint() {
    const el = $('sbSse');
    if (!el) return;
    if (state.sseDown) {
      el.hidden = false;
      el.textContent = `实时连接断开，重连中…（第 ${state.sseRetry} 次）`;
    } else {
      el.hidden = true;
    }
  }

  // ───────── 成员抽屉 ─────────
  async function openMembers(roomId) {
    $('drawer').hidden = false;
    $('drawerMask').hidden = false;
    $('drawerTitle').textContent = '加载中…';
    $('drawerSub').textContent = roomId;
    $('drawerBody').innerHTML = '';
    try {
      const data = await api(`/api/rooms/${encodeURIComponent(roomId)}/members`);
      const members = Array.isArray(data.members) ? data.members : [];
      $('drawerTitle').textContent = roomDisplayName(data.room_name, roomId).name;

      // 统计：多少人带微信号 / 性别 / 头像，让「数据完整度」可见
      const nAlias = members.filter((m) => m.alias).length;
      const nSex = members.filter((m) => Number(m.sex) > 0).length;
      $('drawerSub').innerHTML = `${esc(roomId)} · ${data.total ?? members.length} 人`
        + `&nbsp;&nbsp;<span style="opacity:.7">微信号 ${nAlias} · `
        + `性别 ${nSex}</span>`;

      if (!members.length) {
        $('drawerBody').innerHTML =
          '<div style="padding:20px;color:var(--text-3);font-size:12px">'
          + '暂无成员快照，先点一次「刷新」</div>';
        return;
      }

      $('drawerBody').innerHTML = members.map((m, i) => {
        const sex = Number(m.sex) || 0;
        const sexHTML = sex === 1
          ? '<span class="sex male" title="男">♂</span>'
          : sex === 2 ? '<span class="sex female" title="女">♀</span>' : '';
        const aliasHTML_ = m.alias
          ? `<span class="m-alias" title="微信号">${esc(m.alias)}</span>` : '';
        return `<div class="member" data-wxid="${esc(m.wxid)}">
          <span class="m-num">${i + 1}</span>
          <div class="m-ava av-c${Math.abs(hashCode(m.wxid || m.name || '?')) % 6}">${
            esc((m.name || m.wxid || '?').slice(0, 1))}<img
              src="/api/avatar/${encodeURIComponent(m.wxid)}"
              data-base="/api/avatar/${encodeURIComponent(m.wxid)}"
              alt="" loading="lazy" onload="${AVATAR_ONLOAD}" onerror="${AVATAR_RETRY}"></div>
          <div class="m-main">
            <div class="m-top">
              <span class="m-name">${esc(m.name || '（无昵称）')}</span>
              ${sexHTML}${aliasHTML_}
            </div>
            <span class="m-wxid">${esc(m.wxid)}</span>
          </div>
          <button class="m-copy" title="复制 wxid" aria-label="复制 wxid">
            <svg viewBox="0 0 24 24"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>
          </button>
        </div>`;
      }).join('');

      $('drawerBody').querySelectorAll('.member').forEach((row) => {
        const btn = row.querySelector('.m-copy');
        if (btn) {
          btn.onclick = async (ev) => {
            ev.stopPropagation();
            const ok = await copyText(row.dataset.wxid);
            toast(ok ? '已复制 wxid' : '复制失败', ok ? 'ok' : 'err');
          };
        }
      });
    } catch (e) {
      $('drawerTitle').textContent = '加载失败';
      $('drawerBody').innerHTML = `<div style="padding:20px;color:var(--kick);font-size:12px">${esc(e.message)}</div>`;
    }
  }

  function closeDrawer() {
    $('drawer').hidden = true;
    $('drawerMask').hidden = true;
  }

  // ───────── 管理群 ─────────
  let picked = new Set();

  async function openManage() {
    $('modalMask').hidden = false;
    $('modalBody').innerHTML = '<div style="padding:18px;color:var(--text-3);font-size:12px">扫描群列表中…</div>';
    $('modalStatus').textContent = '';
    picked = new Set();
    try {
      const data = await api('/api/discover');
      if (data.error) {
        $('modalBody').innerHTML =
          `<div style="padding:18px;color:var(--kick);font-size:12px">${esc(data.error)}</div>`;
        return;
      }
      if (!data.rooms.length) {
        $('modalBody').innerHTML = '<div style="padding:18px;color:var(--text-3);font-size:12px">没有发现任何群</div>';
        return;
      }
      data.rooms.forEach((r) => { if (r.watched) picked.add(r.room_id); });

      // 搜索过滤：manageRooms 保留全量，renderPicks 按关键词渲染
      const manageRooms = data.rooms;
      const searchEl = $('modalSearch');
      if (searchEl) searchEl.value = '';
      let currentList = manageRooms;   // 全选/反选作用于当前（过滤后的）列表

      function updateSelInfo() {
        $('modalSelInfo').textContent =
          `已选 ${picked.size} / ${manageRooms.length} 个`;
        $('modalStatus').textContent = `已选 ${picked.size} 个`;
      }

      function renderPicks(kw) {
        const q = (kw || '').trim().toLowerCase();
        const list = q
          ? manageRooms.filter((r) => {
              const disp = roomDisplayName(r.room_name, r.room_id);
              return (r.room_name || '').toLowerCase().includes(q) ||
                     (r.room_id || '').toLowerCase().includes(q) ||
                     (disp.name || '').toLowerCase().includes(q);
            })
          : manageRooms;
        currentList = list;
        if (!list.length) {
          $('modalBody').innerHTML =
            '<div style="padding:18px;color:var(--text-3);font-size:12px">没有匹配的群</div>';
          updateSelInfo();
          return;
        }
        $('modalBody').innerHTML = list.map((r) => {
          const disp = roomDisplayName(r.room_name, r.room_id);
          return `
          <div class="pick ${picked.has(r.room_id) ? 'on' : ''}" data-id="${esc(r.room_id)}">
            <span class="check">✓</span>
            <div class="room-meta">
              <div class="room-name">${esc(disp.name)}${disp.unnamed ? ' <span class="unnamed-tag">未保存</span>' : ''}</div>
              <div class="room-sub">${esc(r.room_id)}${r.member_count != null ? ' · ' + r.member_count + ' 人' : ''}</div>
            </div>
          </div>`;}).join('');
        $('modalBody').querySelectorAll('.pick').forEach((el) => {
          el.onclick = () => {
            const id = el.dataset.id;
            if (picked.has(id)) { picked.delete(id); el.classList.remove('on'); }
            else { picked.add(id); el.classList.add('on'); }
            updateSelInfo();
          };
        });
        updateSelInfo();
      }

      function curKw() { return searchEl ? searchEl.value : ''; }

      // 全选 / 反选 / 清空（全选受当前搜索过滤影响）
      $('modalSelectAll').onclick = () => {
        currentList.forEach((r) => picked.add(r.room_id));
        renderPicks(curKw());
      };
      $('modalInvert').onclick = () => {
        currentList.forEach((r) => {
          if (picked.has(r.room_id)) picked.delete(r.room_id);
          else picked.add(r.room_id);
        });
        renderPicks(curKw());
      };
      $('modalClearSel').onclick = () => {
        picked.clear();
        renderPicks(curKw());
      };

      if (searchEl) searchEl.oninput = (e) => renderPicks(e.target.value);
      renderPicks('');
    } catch (e) {
      $('modalBody').innerHTML = `<div style="padding:18px;color:var(--kick);font-size:12px">${esc(e.message)}</div>`;
    }
  }

  async function saveRooms() {
    if (!picked.size) { toast('至少选一个群', 'err'); return; }
    try {
      const res = await api('/api/rooms?ids=' + encodeURIComponent([...picked].join(',')));
      // 后端返回 {watched, saved, baselining}；防御旧后端返回数组/其它形状
      const n = (res && typeof res === 'object' && !Array.isArray(res) && typeof res.watched === 'number')
        ? res.watched : picked.size;
      const saved = res && typeof res === 'object' && !Array.isArray(res) ? !!res.saved : false;
      const baselining = res && typeof res === 'object' && !Array.isArray(res) ? !!res.baselining : false;
      if (res && res.error) { toast('保存失败：' + res.error, 'err'); return; }
      toast(`已监控 ${n} 个群${saved ? '，配置已保存' : ''}${baselining ? '，后台建档中…' : ''}`, 'ok');
      $('modalMask').hidden = true;
      await refreshAll();
      await loadEvents(true);
    } catch (e) {
      toast('保存失败：' + e.message, 'err');
    }
  }

  // ───────── 交互绑定 ─────────
  // ───────── 筛选 chip 区 ─────────
  function updateFilterHint() {
    const hint = $('filterHint');
    const box = $('filterChips');
    if (!hint || !box) return;

    const chips = [];
    if (state.room) {
      const r = state.rooms.find((x) => x.room_id === state.room);
      chips.push({
        k: 'room',
        label: '群：' + (r ? roomDisplayName(r.room_name, r.room_id).name : state.room),
      });
    }
    if (state.action) {
      chips.push({ k: 'action', label: '类型：' + (LABEL[state.action] || state.action) });
    }
    if (state.range !== 'all') {
      chips.push({ k: 'range', label: '时间：' + (RANGE_LABEL[state.range] || state.range) });
    }
    if (state.q) {
      chips.push({ k: 'q', label: '关键词：' + state.q });
    }

    if (!chips.length) { hint.hidden = true; box.innerHTML = ''; return; }
    hint.hidden = false;
    box.innerHTML = chips.map((c) =>
      `<span class="chip" data-chip="${c.k}">
         ${esc(c.label)}
         <button class="chip-x" data-drop="${c.k}" title="移除该条件">×</button>
       </span>`).join('');

    box.querySelectorAll('[data-drop]').forEach((btn) => {
      btn.onclick = () => dropFilter(btn.dataset.drop);
    });
  }

  function dropFilter(kind) {
    if (kind === 'room') { state.room = ''; renderRooms(); }
    else if (kind === 'action') {
      state.action = '';
      document.querySelectorAll('.tab').forEach((t) =>
        t.classList.toggle('active', t.dataset.action === ''));
    } else if (kind === 'range') {
      state.range = 'all';
      const rs = $('rangeSel'); if (rs) rs.value = 'all';
    } else if (kind === 'q') {
      state.q = '';
      const se = $('search'); if (se) se.value = '';
      const sc = $('searchClear'); if (sc) sc.hidden = true;
    }
    updateFilterHint();
    loadEvents(true);
  }

  // 两个开关抽成函数：顶部工具栏、通知中心、设置页都调它，
  // 谁调用谁负责在 await 之后刷新自己的界面。
  async function toggleNotify() {
    return withBusy($('btnNotify'), async () => {
      const want = !state.notifyEnabled;
      state.notifyEnabled = want;
      $('btnNotify').className = 'switch' + (want ? ' on' : '');
      try {
        const r = await api('/api/notify?on=' + (want ? 1 : 0));
        state.notifyEnabled = r.enabled;
        const b = $('btnNotify');
        b.className = 'switch' + (r.enabled ? ' on' : '');
        b.setAttribute('aria-checked', String(r.enabled));
        toast(r.enabled ? '外部推送已开启' : '外部推送已暂停', 'ok');
      } catch (err) {
        state.notifyEnabled = !want;      // 回滚
        $('btnNotify').className = 'switch' + (!want ? ' on' : '');
        throw err;
      }
    }, { errText: '告警开关切换失败' });
  }

  async function toggleRecall() {
    return withBusy($('btnRecall'), async () => {
      const want = !state.recallMonitoring;
      state.recallMonitoring = want;
      $('btnRecall').className = 'switch' + (want ? ' on' : '');
      try {
        const r = await api('/api/recall?on=' + (want ? 1 : 0));
        state.recallMonitoring = !!r.enabled;
        const b = $('btnRecall');
        b.className = 'switch' + (state.recallMonitoring ? ' on' : '');
        b.setAttribute('aria-checked', String(state.recallMonitoring));
        toast(state.recallMonitoring
          ? (r.saved ? '撤回监听已开启，开始缓冲原文' : '撤回监听已开启（配置未持久化）')
          : (r.saved ? '撤回监听已关闭，不再记录撤回' : '撤回监听已关闭'), 'ok');
      } catch (err) {
        state.recallMonitoring = !want;
        $('btnRecall').className = 'switch' + (!want ? ' on' : '');
        throw err;
      }
    }, { errText: '撤回监控切换失败' });
  }

  function bind() {
    // 微信断开/重连（在连接状态 pill 里的那个旋转图标）
    const wxRe = $('wxReconnect');
    if (wxRe) {
      wxRe.onclick = async () => {
        if (wxRe.disabled) return;
        const wasOn = !state.status || !!state.status.login;
        wxRe.disabled = true;
        wxRe.classList.add('busy');
        toast(wasOn ? '正在断开并重连微信…' : '正在重连微信…', 'info');
        try {
          const r = await api('/api/reconnect', { method: 'GET' });
          // 给后端一点时间把连接状态落定，再刷新界面（原先用不存在的 sleep() 直接报错）
          await new Promise((res) => setTimeout(res, 400));
          await loadStatus(true);
          if (r && r.ok) {
            toast('已重新连接微信', 'ok');
          } else {
            toast((r && r.error) || '重连失败，微信可能仍未登录', 'err');
          }
        } catch (e) {
          toast('重连失败：' + e.message, 'err');
        } finally {
          wxRe.classList.remove('busy');
          wxRe.disabled = false;
        }
      };
    }

    $('tabs').onclick = (e) => {
      const btn = e.target.closest('.tab');
      if (!btn) return;
      document.querySelectorAll('.tab').forEach((t) => {
        const on = t === btn;
        t.classList.toggle('active', on);
        t.setAttribute('aria-selected', on ? 'true' : 'false');
      });
      state.action = btn.dataset.action;
      loadEvents(true);
    };

    let searchTimer = null;
    $('search').oninput = (e) => {
      clearTimeout(searchTimer);
      const v = e.target.value.trim();
      const sc = $('searchClear');
      if (sc) sc.hidden = !e.target.value;
      searchTimer = setTimeout(() => {
        state.q = v;
        updateFilterHint();
        loadEvents(true);
      }, 300);
    };
    const scBtn = $('searchClear');
    if (scBtn) {
      scBtn.onclick = () => {
        $('search').value = '';
        state.q = '';
        scBtn.hidden = true;
        $('search').focus();
        updateFilterHint();
        loadEvents(true);
      };
    }

    // 时间范围：天数一多时用范围收窄，避免首屏堆几百条
    const rangeSel = $('rangeSel');
    if (rangeSel) {
      rangeSel.value = state.range;
      rangeSel.onchange = () => throttle('range', 200, () => {
        state.range = rangeSel.value;
        state.collapsed = new Set();
        updateFilterHint();
        loadEvents(true);
      });
    }

    $('clearFilter').onclick = () => clearAllFilters();

    // ── 滚动：回到顶部 / 新事件浮标 / 位置记忆 ──
    const streamEl = $('stream');
    if (streamEl) {
      streamEl.addEventListener('scroll', () => {
        updateScrollButtons();
        saveScrollPos();
      }, { passive: true });
    }
    const toTopBtn = $('toTop');
    if (toTopBtn) {
      toTopBtn.onclick = () => {
        $('stream').scrollTo({ top: 0, behavior: 'smooth' });
        hideNewPill();
      };
    }
    const newPillBtn = $('newPill');
    if (newPillBtn) {
      newPillBtn.onclick = () => {
        $('stream').scrollTo({ top: 0, behavior: 'smooth' });
        hideNewPill();
      };
    }

    // ── 详情面板：上一条 / 下一条 ──
    const dtPrev = $('dtPrev');
    if (dtPrev) dtPrev.onclick = () => stepDetail(-1);
    const dtNext = $('dtNext');
    if (dtNext) dtNext.onclick = () => stepDetail(1);

    // 侧栏群列表搜索（纯客户端过滤，输入即时生效）
    $('roomSearch').oninput = (e) => {
      state.roomQ = e.target.value;
      renderRooms();
    };

    $('btnRefresh').onclick = (e) => withBusy(e.currentTarget, async () => {
      const r = await api('/api/refresh');
      toast(r.new_events > 0 ? `发现 ${r.new_events} 个新变动` : '已刷新，没有变化',
            r.new_events > 0 ? 'ok' : '');
      await refreshAll();
      await loadEvents(true);
      await loadTrend();
    }, { errText: '刷新失败' });

    // 开关：乐观切换 + 失败回滚 + 期间禁用
    $('btnNotify').onclick = toggleNotify;
    $('btnRecall').onclick = toggleRecall;

    // 侧栏「只看今日有事件」筛选
    const rfb = $('btnRoomFilter');
    if (rfb) {
      rfb.onclick = () => {
        state.roomOnlyToday = !state.roomOnlyToday;
        rfb.classList.toggle('on', state.roomOnlyToday);
        rfb.setAttribute('aria-pressed', String(state.roomOnlyToday));
        renderRooms();
      };
    }

    // 排序切换
    const bs = $('btnSort');
    if (bs) {
      bs.onclick = () => {
        state.sortDesc = !state.sortDesc;
        bs.innerHTML = `${state.sortDesc ? '最新在前' : '最早在前'}`
          + `<svg viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg>`;
        loadEvents(true);
      };
    }

    // 详情面板关闭
    const dc = $('detailClose');
    if (dc) {
      dc.onclick = () => closeDetail();
    }

    // 查看群详情 → 打开成员抽屉
    const brd = $('btnRoomDetail');
    if (brd) {
      brd.onclick = () => {
        if (state.selected && state.selected.room_id) openMembers(state.selected.room_id);
      };
    }

    // 导航：切换页面（顶部铃铛/齿轮已移除，唯一入口在这里）
    $('nav').querySelectorAll('.nav-item').forEach((btn) => {
      btn.onclick = () => {
        const page = btn.dataset.page;
        $('nav').querySelectorAll('.nav-item').forEach((b) => {
          const on = b === btn;
          b.classList.toggle('active', on);
          if (on) b.setAttribute('aria-current', 'page');
          else b.removeAttribute('aria-current');
        });
        // 通知中心 = 已读
        if (page === 'notify') {
          state.lastSeen = Date.now() / 1000;
          api('/api/ui-state?last_seen=1').catch(() => {});
          state.unread = 0;
          const nb = $('navNotifyBadge');
          if (nb) nb.hidden = true;
          document.title = '群聊守护';
        }
        switchPage(page, btn);
        // 切回首页时刷新一次事件（其他页可能改过筛选）
        if (page === 'live') {
          loadEvents(true);
        }
      };
    });

    // 底部刷新（与主刷新共用忙碌态）
    const sbr = $('sbRefresh');
    if (sbr) sbr.onclick = () => $('btnRefresh').click();
    const bsh = $('btnShortcutHelp');
    if (bsh) bsh.onclick = toggleShortcutHelp;

    $('modalClose').onclick = () => { $('modalMask').hidden = true; };
    $('modalCancel').onclick = () => { $('modalMask').hidden = true; };
    $('modalSave').onclick = (e) => withBusy(e.currentTarget, saveRooms,
                                             { errText: '保存监控群失败' });
    $('drawerClose').onclick = closeDrawer;
    $('drawerMask').onclick = closeDrawer;

    // 加载更早：忙碌期间禁用，回来恢复
    $('loadMore').onclick = (e) => {
      const btn = e.currentTarget;
      if (btn.dataset.busy === '1') return;
      btn.dataset.busy = '1';
      btn.disabled = true;
      const prev = btn.textContent;
      btn.textContent = '加载中…';
      state.offset = state.events.length;
      Promise.resolve(loadEvents(false)).finally(() => {
        btn.textContent = prev;
        btn.disabled = false;
        btn.dataset.busy = '0';
      });
    };

    bindKeyboard();
  }

  // ───────── 键盘导航 ─────────
  function closeDetail() {
    state.selected = null;
    state.focusIndex = -1;
    document.body.classList.remove('detail-open');
    $('stream').querySelectorAll('.item.sel').forEach((el) => {
      el.classList.remove('sel');
      el.setAttribute('aria-selected', 'false');
    });
    renderDetail();
  }

  // 复制到剪贴板：clipboard API → execCommand 降级（QtWebEngine 常限制前者）
  async function copyText(text) {
    if (!text) return false;
    // ① 优先走后端：QtWebEngine 里 wxmon:// 不是安全上下文，
    //    navigator.clipboard 会被拒，execCommand 也常静默失败。
    try {
      const r = await api('/api/copy?text=' + encodeURIComponent(text));
      if (r && r.ok) return true;
    } catch (_) { /* 继续降级 */ }
    // ② 浏览器环境（Web 版）走标准 API
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) { /* 继续降级 */ }
    // ③ 最后的传统方案
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    } catch (_) {
      return false;
    }
  }

  // 详情面板内上一条 / 下一条
  function stepDetail(delta) {
    const items = focusableItems();
    if (!items.length || !state.selected) return;
    const idx = items.findIndex((el) => el.dataset.key === state.selected.__key);
    if (idx < 0) return;
    const next = idx + delta;
    if (next < 0 || next >= items.length) {
      toast(delta < 0 ? '已经是第一条' : '已经是最后一条');
      return;
    }
    const el = items[next];
    const ev = state.events.find((e) =>
      `${e.ts}|${e.wxid || e.name}|${e.action}` === el.dataset.key);
    if (!ev) return;
    state.focusIndex = next;
    selectEvent(ev, { keepFocus: true });
    el.scrollIntoView({ block: 'nearest' });
  }

  function focusableItems() {
    return Array.from($('stream').querySelectorAll('.item'));
  }

  function moveFocus(delta) {
    const items = focusableItems();
    if (!items.length) return;
    let idx = state.focusIndex;
    if (idx < 0) idx = delta > 0 ? -1 : items.length;
    idx = Math.max(0, Math.min(items.length - 1, idx + delta));
    state.focusIndex = idx;
    const el = items[idx];
    items.forEach((n) => n.classList.remove('sel'));
    el.classList.add('sel');
    el.scrollIntoView({ block: 'nearest' });
    const ev = state.events.find((e) =>
      `${e.ts}|${e.wxid || e.name}|${e.action}` === el.dataset.key);
    if (ev) selectEvent(ev, { keepFocus: true });
  }

  function moveRoomFocus(delta) {
    const items = Array.from($('roomList').querySelectorAll('.room-item'));
    if (!items.length) return;
    let idx = state.roomFocusIndex;
    if (idx < 0) idx = delta > 0 ? -1 : items.length;
    idx = Math.max(0, Math.min(items.length - 1, idx + delta));
    state.roomFocusIndex = idx;
    const el = items[idx];
    items.forEach((n) => n.style.outline = '');
    el.style.outline = '2px solid rgba(34,197,94,.6)';
    el.style.outlineOffset = '-2px';
    el.scrollIntoView({ block: 'nearest' });
  }

  function bindKeyboard() {
    document.addEventListener('keydown', (e) => {
      const tag = (e.target.tagName || '').toLowerCase();
      const typing = tag === 'input' || tag === 'select' || tag === 'textarea'
        || e.target.isContentEditable;
      const modalOpen = !$('modalMask').hidden
        || !(document.getElementById('settingsMask') || { hidden: true }).hidden;

      // ── Esc：分层关闭 ──
      if (e.key === 'Escape') {
        if (modalOpen) {
          $('modalMask').hidden = true;
          const sm = document.getElementById('settingsMask');
          if (sm) sm.hidden = true;
          e.preventDefault(); return;
        }
        if (!$('drawer').hidden) { closeDrawer(); e.preventDefault(); return; }
        if (state.selected) { closeDetail(); e.preventDefault(); return; }
        if (state.q || state.action || state.room || state.range !== 'all') {
          clearAllFilters(); e.preventDefault();
        }
        return;
      }

      // 输入框内不劫持单键快捷键
      if (typing) return;

      const stream = $('stream');
      const roomList = $('roomList');
      const inStream = stream.contains(document.activeElement) || document.activeElement === stream;
      const inRooms = roomList.contains(document.activeElement) || document.activeElement === roomList;

      // ── 列表内方向键 ──
      if ((inStream || (!inRooms && state.focusIndex >= 0)) && !modalOpen) {
        if (e.key === 'ArrowDown' || e.key === 'j') { moveFocus(1); e.preventDefault(); return; }
        if (e.key === 'ArrowUp' || e.key === 'k') { moveFocus(-1); e.preventDefault(); return; }
        if (e.key === 'Enter' && state.selected) {
          const panel = $('detailBody');
          if (panel && !panel.hidden) {
            const first = panel.querySelector('button, [tabindex]');
            if (first) first.focus();
          }
          e.preventDefault(); return;
        }
      }
      if (inRooms && !modalOpen) {
        if (e.key === 'ArrowDown' || e.key === 'j') { moveRoomFocus(1); e.preventDefault(); return; }
        if (e.key === 'ArrowUp' || e.key === 'k') { moveRoomFocus(-1); e.preventDefault(); return; }
        if (e.key === 'Enter') {
          const items = roomList.querySelectorAll('.room-item');
          const el = items[state.roomFocusIndex];
          if (el) el.click();
          e.preventDefault(); return;
        }
      }

      // ── 全局单键 ──
      if (e.key === '/') { e.preventDefault(); $('search').focus(); return; }
      if (e.key === 'f') { e.preventDefault(); $('roomSearch').focus(); return; }
      if (e.key === 'r') { e.preventDefault(); $('btnRefresh').click(); return; }
      if (e.key === 't') {
        e.preventDefault();
        const seq = ['dark', 'light', 'system'];
        const next = seq[(seq.indexOf(themePref()) + 1) % seq.length];
        applyTheme(next);
        toast('主题：' + ({ dark: '深色', light: '浅色', system: '跟随系统' }[next]), 'ok');
        return;
      }
      if (e.key === '?') { e.preventDefault(); toggleShortcutHelp(); return; }
    });
  }

  // ───────── 快捷键帮助 ─────────
  function toggleShortcutHelp() {
    const exist = document.getElementById('shortcutHelp');
    if (exist) { exist.hidden = !exist.hidden; return; }
    const rows = [
      ['/ 、 f', '聚焦事件搜索 / 群聊搜索'],
      ['↓ / j 、 ↑ / k', '事件列表上下移动'],
      ['Enter', '进入右侧详情面板'],
      ['Esc', '逐层关闭：弹窗 → 抽屉 → 详情 → 清筛选'],
      ['r', '立即刷新'],
      ['t', '切换深色 / 浅色主题'],
      ['?', '显示 / 隐藏本帮助'],
    ];
    const el = document.createElement('div');
    el.id = 'shortcutHelp';
    el.className = 'modal-mask';
    el.innerHTML = `<div class="modal" style="width:min(440px,92vw)">
      <div class="modal-head"><h2>键盘快捷键</h2>
        <button class="icon-btn" data-close><svg viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
      </div>
      <div class="modal-body" style="padding:4px 18px 16px">
        ${rows.map(([k, d]) => `<div class="dt-field">
          <span class="f-label" style="font-family:var(--mono);color:var(--text)">${k}</span>
          <span class="f-val" style="color:var(--text-3);font-weight:400">${d}</span>
        </div>`).join('')}
      </div>
    </div>`;
    el.addEventListener('click', (ev) => {
      if (ev.target === el || ev.target.closest('[data-close]')) el.hidden = true;
    });
    document.body.appendChild(el);
  }

  // ───────── 主题 ─────────
  // 主题偏好：'dark' | 'light' | 'system'（跟随系统）。
  // body[data-theme] 只承载解析后的 light/dark（CSS 只认这两个），
  // 偏好本身存在 config.yaml 的 prefs.theme，由 /api/status 带回、改动走 /api/theme。
  //
  // 早期版本存 localStorage，结果被 QtWebEngine 的 LevelDB 拖慢：跑久之后
  // 冷启动第一次 getItem 能卡 5.5 秒，首屏 2.5s → 8s。改后端存储后启动路径
  // 完全不再碰浏览器存储。
  let themePrefCache = 'dark';

  function themePref() {
    return themePrefCache === 'light' || themePrefCache === 'system'
      ? themePrefCache : 'dark';
  }

  function systemTheme() {
    // 只用后端读到的 Windows 应用主题（/api/status 的 system_theme）
    const st = state.status && state.status.system_theme;
    return st === 'light' ? 'light' : 'dark';
  }

  function applyTheme(pref, persist = true) {
    if (pref !== 'light' && pref !== 'dark' && pref !== 'system') pref = 'dark';
    themePrefCache = pref;
    const resolved = pref === 'system' ? systemTheme() : pref;
    document.body.dataset.theme = resolved;
    document.body.dataset.themePref = pref;
    if (persist) api('/api/theme?value=' + pref).catch(() => {});
  }

  function initTheme() {
    // 启动只设默认深色；真正的偏好在 /api/status 回来后由 applyThemeFromStatus 应用
    applyTheme(themePrefCache, false);
  }

  function applyThemeFromStatus(s) {
    const pref = s && s.theme_pref;
    if (pref !== 'light' && pref !== 'dark' && pref !== 'system') return;
    if (pref === themePrefCache && pref !== 'system') return;
    applyTheme(pref, false);
  }

  // ───────── 设置弹窗（复用现有能力：告警/撤回/主题/退出） ─────────
  function openSettings() {
    const existing = document.getElementById('settingsMask');
    if (existing) { existing.hidden = false; return; }
    const pref = themePref();
    const prefLabel = { dark: '深色', light: '浅色', system: '跟随系统' }[pref] || '深色';
    const mask = document.createElement('div');
    mask.id = 'settingsMask';
    mask.className = 'modal-mask';
    mask.innerHTML = `
      <div class="modal" style="width:min(460px,92vw)">
        <div class="modal-head"><h2>软件设置</h2>
          <button class="icon-btn" data-close><svg viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
        </div>
        <div class="modal-body" style="padding:6px 18px 16px">
          <div class="toggle-row" style="margin-bottom:8px">
            <span class="tr-ico"><svg viewBox="0 0 24 24"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/></svg></span>
            <span class="tr-label">事件告警推送</span>
            <button class="switch ${state.notifyEnabled ? 'on' : ''}" data-act="notify"><i></i></button>
          </div>
          <div class="toggle-row" style="margin-bottom:8px">
            <span class="tr-ico"><svg viewBox="0 0 24 24"><path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></svg></span>
            <span class="tr-label">撤回消息监控</span>
            <button class="switch ${state.recallMonitoring ? 'on' : ''}" data-act="recall"><i></i></button>
          </div>
          <div class="toggle-row" style="margin-bottom:8px">
            <span class="tr-ico"><svg viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1 1 11.2 3 7 7 0 0 0 21 12.8z"/></svg></span>
            <span class="tr-label">主题：<b data-f="theme" style="color:var(--text)">${prefLabel}</b></span>
            <button class="btn-ghost" data-act="theme" title="点击切换：深色 → 浅色 → 跟随系统">切换</button>
          </div>
          <div class="dt-field" style="border-top:1px solid var(--line-soft);padding-top:10px;margin-top:4px">
            <span class="f-label">运行时长</span>
            <span class="f-val num" data-f="uptime">—</span>
          </div>
          <div class="dt-field">
            <span class="f-label">最近同步</span>
            <span class="f-val" data-f="sync">—</span>
          </div>
          <div class="dt-field">
            <span class="f-label">数据目录</span>
            <span class="f-val num" style="font-size:10.5px;max-width:230px" data-f="db">—</span>
          </div>
        </div>
        <div class="modal-foot">
          <span></span>
          <div>
            <button class="btn danger" data-act="quit">退出程序</button>
            <button class="btn primary" data-close>完成</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(mask);

    const s = state.status || {};
    mask.querySelector('[data-f="uptime"]').textContent = fmtUptime(s.uptime || 0);
    const ls = s.last_poll_at || (s.stats && s.stats.last_event_ts) || 0;
    mask.querySelector('[data-f="sync"]').textContent = ls ? relTime(ls) || '刚刚' : '—';
    mask.querySelector('[data-f="db"]').textContent = s.db_path || '—';

    mask.addEventListener('click', async (e) => {
      if (e.target === mask) { mask.hidden = true; return; }
      const closeBtn = e.target.closest('[data-close]');
      if (closeBtn) { mask.hidden = true; return; }
      const actBtn = e.target.closest('[data-act]');
      if (!actBtn) return;
      const act = actBtn.dataset.act;
      if (act === 'quit') {
        if (!confirm('确定退出程序？')) return;
        try {
          const r = await api('/api/shutdown');
          if (r.ok) {
            modalMaskHide(mask);
            document.body.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100vh;color:#888;font-family:system-ui">程序已退出</div>';
          }
        } catch (err) {
          toast(err.message || '退出失败，请手动关闭进程', 'err');
        }
        return;
      }
      if (act === 'theme') {
        // 三态循环：深色 → 浅色 → 跟随系统 → 深色
        const seq = ['dark', 'light', 'system'];
        const i = seq.indexOf(themePref());
        const next = seq[(i + 1) % seq.length];
        applyTheme(next);
        const label = { dark: '深色', light: '浅色', system: '跟随系统' }[next];
        const lb = mask.querySelector('[data-f="theme"]');
        if (lb) lb.textContent = label;
        toast('主题：' + label, 'ok');
        return;
      }
      if (act === 'notify') { actBtn.click(); $('btnNotify').click(); return; }
      if (act === 'recall') { $('btnRecall').click(); return; }
    });
  }

  function modalMaskHide(el) { if (el) el.hidden = true; }

  // ───────── 启动 ─────────
  async function boot() {
    initTheme();
    loadRoomRead();
    bind();

    // 深链：?room=xxx&action=kick&open=members|manage
    const qs = new URLSearchParams(location.search);
    const deepRoom = qs.get('room');
    const deepAction = qs.get('action');
    const deepOpen = qs.get('open');
    if (deepAction) {
      state.action = deepAction;
      document.querySelectorAll('.tab').forEach((t) =>
        t.classList.toggle('active', t.dataset.action === deepAction));
    }
    if (deepRoom) state.room = deepRoom;

    await loadPins();
    await refreshAll();
    await loadEvents(true);
    await loadTrend();
    updateFilterHint();

    if (deepOpen === 'manage') openManage();
    if (deepOpen === 'members' && deepRoom) openMembers(deepRoom);

    if (NOSSE) {
      // 桌面端：事件由 EventPusher（runJavaScript）实时推送，这里只做低频兜底。
      // 早先每 5s 调 loadEvents(true) 会全量重绘事件列表 —— 既吃 CPU，
      // 又把用户的日期展开状态和滚动位置反复重置，故移除。
      setInterval(loadStatus, 30000);
      setInterval(() => { loadRooms(); loadTrend(); }, 60000);
    } else {
      connectStream();
      setInterval(loadStatus, 30000);
    }
  }

// 群聊守护 · 导航页模块（群聊管理 / 事件记录 / 通知中心 / 软件设置 / 账号与服务）
// 作为 app.js 的扩展片段，在主 IIFE 内被引用。全部数据来自真实 API。

/* ───────── 页面路由 ───────── */
function switchPage(page, navBtn) {
  state.page = page;
  const live = document.getElementById('pageLive');
  const gen = document.getElementById('pageGeneric');
  if (!live || !gen) return;

  if (page === 'live') {
    live.hidden = false;
    gen.hidden = true;
    gen.innerHTML = '';
    return;
  }
  live.hidden = true;
  gen.hidden = false;
  renderPage(page, gen);
  // 统计类页面：进页面时顺手拉一次最新数据（不阻塞渲染；数据回来会重画本页）
  if (page === 'notify' || page === 'account') {
    loadStatus();
    loadRooms();
  }
}

function renderPage(page, host) {
  const T = {
    manage: { title: '群聊管理', desc: '勾选要监控的群，保存后立即生效' },
    events: { title: '事件记录', desc: '全部历史事件，支持筛选与导出' },
    notify: { title: '通知中心', desc: '今日事件概览与推送配置' },
    settings: { title: '软件设置', desc: '监控行为、外观、数据与危险操作' },
    account: { title: '账号与服务', desc: '微信连接、监听服务与数据概况' },
  }[page] || { title: page, desc: '' };

  host.innerHTML = `<div class="page-head">
      <div class="ph-text">
        <h2>${esc(T.title)}</h2>
        <span>${esc(T.desc)}</span>
      </div>
      <div class="ph-actions" id="pageActions"></div>
    </div>
    <div class="page-body" id="pageBody"><div class="sk-wrap">${
      ('<div class="sk"><div class="sk-ava"></div><div class="sk-main">'
       + '<div class="sk-line w40"></div><div class="sk-line w64"></div></div></div>').repeat(4)
    }</div></div>`;

  if (page === 'manage') renderManagePage();
  else if (page === 'events') renderEventsPage();
  else if (page === 'notify') renderNotifyPage();
  else if (page === 'settings') renderSettingsPage();
  else if (page === 'account') renderAccountPage();
}

/* ───────── 1. 群聊管理 ───────── */
async function renderManagePage() {
  const body = document.getElementById('pageBody');
  const actions = document.getElementById('pageActions');
  if (!body) return;

  let data;
  try {
    data = await api('/api/discover?force=1');   // 强制重扫，才能看到刚加入的群
  } catch (e) {
    body.innerHTML = `<div class="empty" data-empty="error">
      <svg viewBox="0 0 24 24"><path d="m21.7 18-8-14a2 2 0 0 0-3.4 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3z"/><path d="M12 9v4M12 17h.01"/></svg>
      <p>群列表加载失败</p><span>${esc(e.message)}</span>
      <button class="btn-ghost empty-cta" data-act="retry">重试</button></div>`;
    const b = body.querySelector('[data-act="retry"]');
    if (b) b.onclick = () => withBusy(b, renderManagePage, { errText: '重试失败' });
    return;
  }
  if (data.error) {
    body.innerHTML = `<div class="empty"><svg viewBox="0 0 24 24"><path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z"/><path d="M12 8v4M12 16h.01"/></svg>
      <p>无法读取群列表</p><span>${esc(data.error)}</span></div>`;
    return;
  }

  const all = data.rooms || [];
  const picked = new Set(all.filter((r) => r.watched).map((r) => r.room_id));
  let keyword = '';

  actions.innerHTML = `
    <div class="search" style="width:200px">
      <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
      <input type="text" id="mpSearch" placeholder="搜索群名 / roomid" aria-label="搜索群">
    </div>
    <button class="btn" id="mpRescan" title="重新扫描微信里的群（含刚加入的）">重新扫描</button>
    <button class="btn" id="mpAll">全选</button>
    <button class="btn" id="mpInvert">反选</button>
    <button class="btn" id="mpClear">清空</button>
    <span class="mp-sel" id="mpSel">已选 ${picked.size}</span>
    <button class="btn primary" id="mpSave">保存</button>`;

  const filtered = () => {
    const q = keyword.trim().toLowerCase();
    if (!q) return all;
    return all.filter((r) => {
      const d = roomDisplayName(r.room_name, r.room_id);
      return (r.room_name || '').toLowerCase().includes(q)
        || (r.room_id || '').toLowerCase().includes(q)
        || (d.name || '').toLowerCase().includes(q);
    });
  };

  const paint = () => {
    const list = filtered();
    const selEl = document.getElementById('mpSel');
    if (selEl) selEl.textContent = `已选 ${picked.size} / ${all.length}`;
    if (!list.length) {
      body.innerHTML = `<div class="empty"><svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
        <p>没有匹配的群</p><span>换个关键词试试</span></div>`;
      return;
    }
    body.innerHTML = `<div class="mp-list" role="list">${list.map((r) => {
      const d = roomDisplayName(r.room_name, r.room_id);
      const on = picked.has(r.room_id);
      return `<div class="mp-row ${on ? 'on' : ''}" data-id="${esc(r.room_id)}"
                   role="listitem" aria-selected="${on}">
        <span class="mp-check ${on ? 'on' : ''}" aria-hidden="true"></span>
        <div class="mp-meta">
          <div class="mp-name">${esc(d.name)}
            ${d.unnamed ? '<span class="unnamed-tag">未保存</span>' : ''}
            ${r.watched ? '<span class="mp-badge">监控中</span>' : ''}</div>
          <div class="mp-sub">${esc(r.room_id)}${r.member_count != null ? ' · ' + r.member_count + ' 人' : ''}</div>
        </div>
      </div>`;
    }).join('')}</div>`;

    body.querySelectorAll('.mp-row').forEach((row) => {
      row.onclick = () => {
        const id = row.dataset.id;
        if (picked.has(id)) picked.delete(id); else picked.add(id);
        paint();
      };
    });

    // 从右键菜单「在群聊管理中定位」进来：滚到该群并闪烁提示。
    // 用 requestAnimationFrame 等布局完成后再量位置；高亮保持到用户下次操作。
    if (pendingLocate) {
      const locateId = pendingLocate;
      pendingLocate = null;
      // 直接比 dataset.id，不用属性选择器 —— room_id 里带 @，拼 CSS 选择器
      // 容易踩转义坑（CSS.escape 对属性值并不适用）
      const target = Array.from(body.querySelectorAll('.mp-row'))
        .find((el) => el.dataset.id === locateId);
      if (target) {
        requestAnimationFrame(() => {
          target.scrollIntoView({ block: 'center', behavior: 'smooth' });
          target.classList.add('mp-flash');
          // 4 次脉冲（600ms × 4 ≈ 2.4s）后移除类，避免下次重绘残留
          setTimeout(() => target.classList.remove('mp-flash'), 2600);
        });
      } else {
        toast('列表里没找到该群（可能已不在微信列表里）', 'err');
      }
    }
  };

  const searchEl = document.getElementById('mpSearch');
  if (searchEl) {
    searchEl.oninput = () => { keyword = searchEl.value; paint(); };
  }
  const q = (sel) => document.getElementById(sel);
  if (q('mpRescan')) q('mpRescan').onclick = (e) => withBusy(e.currentTarget, async () => {
    await renderManagePage();
    toast('已重新扫描群列表', 'ok');
  }, { errText: '扫描失败' });
  if (q('mpAll')) q('mpAll').onclick = () => { filtered().forEach((r) => picked.add(r.room_id)); paint(); };
  if (q('mpInvert')) q('mpInvert').onclick = () => {
    filtered().forEach((r) => {
      if (picked.has(r.room_id)) picked.delete(r.room_id); else picked.add(r.room_id);
    });
    paint();
  };
  if (q('mpClear')) q('mpClear').onclick = () => { picked.clear(); paint(); };
  if (q('mpSave')) q('mpSave').onclick = (e) => withBusy(e.currentTarget, async () => {
    if (!picked.size) { toast('至少选一个群', 'err'); return; }
    const res = await api('/api/rooms?ids=' + encodeURIComponent([...picked].join(',')));
    const n = (res && typeof res.watched === 'number') ? res.watched : picked.size;
    toast(`已监控 ${n} 个群${res && res.saved ? '，配置已保存' : ''}`
      + `${res && res.baselining ? '，后台建档中…' : ''}`, 'ok');
    await refreshAll();
    await loadEvents(true);
    await loadTrend();
  }, { errText: '保存失败' });

  paint();
}

/* ───────── 2. 事件记录 ───────── */
let evPage = { offset: 0, total: 0, rows: [], action: '', range: 'all', q: '' };

async function renderEventsPage() {
  const body = document.getElementById('pageBody');
  const actions = document.getElementById('pageActions');
  if (!body) return;

  actions.innerHTML = `
    <div class="search" style="width:200px">
      <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
      <input type="text" id="epSearch" value="${esc(evPage.q)}" placeholder="搜索昵称 / wxid / 群名" aria-label="搜索事件">
    </div>
    <div class="range-pick">
      <select id="epRange" aria-label="时间范围">
        <option value="all">全部时间</option>
        <option value="today">今天</option>
        <option value="yesterday">昨天</option>
        <option value="7d">近 7 天</option>
        <option value="30d">近 30 天</option>
        <option value="90d">近 90 天</option>
      </select>
    </div>
    <button class="btn" id="epExport">导出 CSV</button>`;

  const paint = async (reset) => {
    if (reset) evPage.offset = 0;
    body.innerHTML = `<div class="sk-wrap">${'<div class="sk"><div class="sk-ava"></div><div class="sk-main"><div class="sk-line w40"></div><div class="sk-line w64"></div></div></div>'.repeat(6)}</div>`;
    const params = new URLSearchParams();
    if (evPage.action) params.set('action', evPage.action);
    if (evPage.q) params.set('q', evPage.q);
    if (evPage.range !== 'all') params.set('range', evPage.range);
    params.set('limit', '200');
    params.set('offset', String(evPage.offset));
    let data;
    try {
      data = await api('/api/events?' + params.toString());
    } catch (e) {
      body.innerHTML = `<div class="empty"><svg viewBox="0 0 24 24"><path d="m21.7 18-8-14a2 2 0 0 0-3.4 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3z"/><path d="M12 9v4M12 17h.01"/></svg>
        <p>加载失败</p><span>${esc(e.message)}</span></div>`;
      return;
    }
    evPage.total = data.total;
    if (reset) evPage.rows = data.events; else evPage.rows = evPage.rows.concat(data.events);
    evPage.offset = evPage.rows.length;

    const tabs = [
      ['', '全部'], ['leave', '主动退群'], ['kick', '被踢出群'],
      ['join', '加入群聊'], ['recall', '撤回事件'],
    ];
    body.innerHTML = `
      <div class="tabs" id="epTabs" style="margin-bottom:10px">
        ${tabs.map(([k, v]) => `<button class="tab ${evPage.action === k ? 'active' : ''}"
          data-a="${k}" aria-selected="${evPage.action === k}">${v}</button>`).join('')}
      </div>
      <div class="ep-count">共 ${evPage.total} 条</div>
      <div class="ep-table" role="list">
        ${evPage.rows.length ? evPage.rows.map((e) => {
          const act = LABEL[e.action] ? e.action : 'unknown';
          return `<div class="ep-row" role="listitem">
            <span class="tag ${act}">${esc(LABEL[act])}</span>
            <span class="ep-who">${esc(e.name || '未知')}</span>
            <span class="ep-room">${esc(roomDisplayName(e.room_name, e.room_id).name)}</span>
            <code class="ep-wxid">${esc(e.wxid || '—')}</code>
            <span class="ep-time num">${fmtFull(e.ts)}</span>
          </div>`;
        }).join('') : `<div class="empty" style="min-height:180px">
          <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
          <p>没有匹配的事件</p></div>`}
      </div>
      ${evPage.rows.length < evPage.total
        ? '<div class="loadmore-wrap"><button class="btn-ghost" id="epMore">加载更多</button></div>' : ''}`;

    body.querySelectorAll('#epTabs .tab').forEach((t) => {
      t.onclick = () => { evPage.action = t.dataset.a; paint(true); };
    });
    const more = document.getElementById('epMore');
    if (more) more.onclick = (e) => withBusy(e.currentTarget, () => paint(false), { quiet: true });

    // 同步到主列表（点行可查看详情）
    body.querySelectorAll('.ep-row').forEach((row, i) => {
      row.onclick = () => {
        const ev = evPage.rows[i];
        if (!ev) return;
        switchPage('live');
        document.querySelectorAll('.nav-item').forEach((b) =>
          b.classList.toggle('active', b.dataset.page === 'live'));
        selectEvent(ev);
      };
    });
  };

  const rs = document.getElementById('epRange');
  if (rs) { rs.value = evPage.range; rs.onchange = () => { evPage.range = rs.value; paint(true); }; }
  const se = document.getElementById('epSearch');
  if (se) {
    let t = null;
    se.oninput = () => {
      clearTimeout(t);
      t = setTimeout(() => { evPage.q = se.value.trim(); paint(true); }, 320);
    };
  }
  const ex = document.getElementById('epExport');
  if (ex) ex.onclick = () => withBusy(ex, () => exportEventsCSV(), { quiet: true });

  await paint(true);
}

function exportEventsCSV() {
  const rows = evPage.rows || [];
  if (!rows.length) { toast('没有可导出的事件', 'err'); return; }
  const head = ['时间', '类型', '昵称', 'wxid', '微信号', '群名', '群ID', '操作人', '来源', '原文'];
  const lines = [head.join(',')];
  rows.forEach((e) => {
    const cols = [
      fmtFull(e.ts), LABEL[e.action] || e.action, e.name || '', e.wxid || '',
      e.alias || '', roomDisplayName(e.room_name, e.room_id).name, e.room_id || '',
      e.operator || '', SRC[e.source] || '', (e.raw || '').replace(/\s+/g, ' '),
    ].map((v) => `"${String(v).replace(/"/g, '""')}"`);
    lines.push(cols.join(','));
  });
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `群聊守护-事件-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  toast(`已导出 ${rows.length} 条事件`, 'ok');
}

/* ───────── 3. 通知中心 ───────── */
function renderNotifyPage() {
  const body = document.getElementById('pageBody');
  const actions = document.getElementById('pageActions');
  if (!body) return;
  actions.innerHTML = '';

  const s = state.stats || {};
  const st = state.status || {};
  const ba = s.by_action_today || {};
  const rows = [
    ['主动退群', 'leave', ba.leave || 0, 'var(--orange)'],
    ['被移出群聊', 'kick', ba.kick || 0, 'var(--red)'],
    ['加入群聊', 'join', ba.join || 0, 'var(--green)'],
    ['撤回消息', 'recall', ba.recall || 0, 'var(--purple)'],
  ];
  const lastSeen = Number(state.lastSeen || 0);
  const lastEvent = s.last_event_ts || 0;
  void lastSeen; void lastEvent;

  // 「未读」在本产品里语义是「今日事件数」，而点进通知中心时已自动标记已读，
  // 所以在这里显示未读数永远是 0（曾出现过这个无意义卡片）。
  // 改为真正有决策价值的「需要关注」：24h 退群最多的群。
  const allRooms = state.rooms || [];
  const hotRooms = allRooms
    .filter((r) => (r.exits_24h || 0) > 0)
    .sort((a, b) => (b.exits_24h || 0) - (a.exits_24h || 0));
  const totalExit = hotRooms.reduce((acc, r) => acc + (r.exits_24h || 0), 0);
  const topRooms = hotRooms.slice(0, 4);
  const ALERT_LINE = 5;      // 单群 24h 退群 ≥5 人算异常，标红

  const topHTML = topRooms.length
    ? topRooms.map((r) => {
      const n = r.exits_24h || 0;
      const hot = n >= ALERT_LINE;
      const d = roomDisplayName(r.room_name, r.room_id);
      return `<button class="nt-room-btn" data-room="${esc(r.room_id)}" title="查看该群事件">
        <span class="nt-dot" style="background:${hot ? 'var(--red)' : 'var(--orange)'}"></span>
        <span class="nt-room-name">${esc(d.name)}</span>
        <b class="num" style="color:${hot ? 'var(--red-lt)' : 'var(--text-2)'}">${n} 人</b>
      </button>`;
    }).join('')
    : '<p class="nt-hint">24 小时内没有退群事件</p>';

  body.innerHTML = `
    <div class="nt-grid">
      <div class="nt-card">
        <h4>今日概览</h4>
        <div class="nt-big"><b>${s.today_all || 0}</b><span>条事件</span></div>
        <div class="nt-rows">
          ${rows.map(([label, k, n, color]) => `
            <div class="nt-row">
              <span class="nt-dot" style="background:${color}"></span>
              <span>${label}</span>
              <b class="num">${n}</b>
            </div>`).join('')}
        </div>
      </div>

      <div class="nt-card">
        <h4>需要关注 · 近 24 小时</h4>
        <div class="nt-big"><b>${totalExit}</b><span>人退群</span></div>
        <div class="nt-rows">
          ${topHTML}
        </div>
        <p class="nt-hint" style="margin-top:10px">
          ${hotRooms.length
    ? `涉及 ${hotRooms.length} 个群 · 点群名查看该群事件`
    : '一切正常，没有群出现成员流失'}
        </p>
      </div>

      <div class="nt-card">
        <h4>推送通道</h4>
        <div class="toggle-row" style="margin-bottom:8px">
          <span class="tr-ico"><svg viewBox="0 0 24 24"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/></svg></span>
          <span class="tr-label">事件告警推送</span>
          <button class="switch ${state.notifyEnabled ? 'on' : ''}" id="ntNotify"
                  role="switch" aria-checked="${state.notifyEnabled}" aria-label="事件告警推送"><i></i></button>
        </div>
        <div class="toggle-row">
          <span class="tr-ico"><svg viewBox="0 0 24 24"><path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></svg></span>
          <span class="tr-label">撤回消息监控</span>
          <button class="switch ${state.recallMonitoring ? 'on' : ''}" id="ntRecall"
                  role="switch" aria-checked="${state.recallMonitoring}" aria-label="撤回消息监控"><i></i></button>
        </div>
        <p class="nt-hint" style="margin-top:10px">
          推送通道在 <code>config.yaml</code> 的 <code>notify.channels</code> 里配置
          ${st.notify_channels ? `（当前 ${st.notify_channels} 个通道）` : '（当前未配置通道，事件只记录不推送）'}。
        </p>
      </div>
    </div>`;

  // 点群名 → 回首页并按该群筛选
  body.querySelectorAll('.nt-room-btn').forEach((btn) => {
    btn.onclick = () => {
      const rid = btn.dataset.room;
      state.room = rid;
      state.action = '';
      state.q = '';
      switchPage('live');
      document.querySelectorAll('.nav-item').forEach((b) =>
        b.classList.toggle('active', b.dataset.page === 'live'));
      renderRooms();
      updateFilterHint();
      loadEvents(true);
    };
  });

  const nn = document.getElementById('ntNotify');
  if (nn) nn.onclick = async () => {
    await toggleNotify();
    if (state.page === 'notify') renderNotifyPage();   // 本页按钮跟着变，不用退出重进
  };
  const nr = document.getElementById('ntRecall');
  if (nr) nr.onclick = async () => {
    await toggleRecall();
    if (state.page === 'notify') renderNotifyPage();
  };
}

/* ───────── 4. 软件设置 ───────── */
function renderSettingsPage() {
  const body = document.getElementById('pageBody');
  const actions = document.getElementById('pageActions');
  if (!body) return;
  actions.innerHTML = '';

  const s = state.status || {};
  const light = document.body.dataset.theme === 'light';
  const pref = themePref();

  body.innerHTML = `
    <div class="st-sec">
      <h4>监控行为</h4>
      <div class="st-row">
        <div><div class="st-name">事件告警推送</div>
          <div class="st-desc">退群 / 被踢事件推送到外部通道</div></div>
        <button class="switch ${state.notifyEnabled ? 'on' : ''}" id="stNotify"
                role="switch" aria-checked="${state.notifyEnabled}" aria-label="事件告警推送"><i></i></button>
      </div>
      <div class="st-row">
        <div><div class="st-name">撤回消息监控</div>
          <div class="st-desc">记录撤回事件并缓冲被撤原文</div></div>
        <button class="switch ${state.recallMonitoring ? 'on' : ''}" id="stRecall"
                role="switch" aria-checked="${state.recallMonitoring}" aria-label="撤回消息监控"><i></i></button>
      </div>
      <div class="st-row">
        <div><div class="st-name">开机自启</div>
          <div class="st-desc">登录 Windows 时自动在后台运行监听（写入当前用户 Run）</div></div>
        <button class="switch ${state.autostart ? 'on' : ''}" id="stAutostart"
                role="switch" aria-checked="${!!state.autostart}" aria-label="开机自启"><i></i></button>
      </div>
      <div class="st-row">
        <div><div class="st-name">轮询间隔</div>
          <div class="st-desc">手动刷新之外的自动比对周期（配置文件项，只读）</div></div>
        <span class="st-val num">${s.poll_interval || '—'} 秒</span>
      </div>
      <div class="st-row">
        <div><div class="st-name">事件驱动</div>
          <div class="st-desc">监听系统消息即时触发</div></div>
        <span class="st-val">${s.event_driven ? '已开启' : '关闭'}</span>
      </div>
    </div>

    <div class="st-sec">
      <h4>外观</h4>
      <div class="st-row">
        <div><div class="st-name">主题</div>
          <div class="st-desc">深色 / 浅色，或跟随 Windows 系统设置自动切换</div></div>
        <div class="theme-pick" id="stThemePick" role="radiogroup" aria-label="主题">
          <button class="tp-btn ${pref === 'dark' ? 'on' : ''}" data-t="dark">深色</button>
          <button class="tp-btn ${pref === 'light' ? 'on' : ''}" data-t="light">浅色</button>
          <button class="tp-btn ${pref === 'system' ? 'on' : ''}" data-t="system">跟随系统</button>
        </div>
      </div>
    </div>

    <div class="st-sec">
      <h4>数据</h4>
      <div class="st-row">
        <div><div class="st-name">数据库</div>
          <div class="st-desc num" style="font-size:10.5px">${esc(s.db_path || '—')}</div></div>
      </div>
      <div class="st-row">
        <div><div class="st-name">配置文件</div>
          <div class="st-desc num" style="font-size:10.5px">${esc(s.config_path || '—')}</div></div>
      </div>
    </div>

    <div class="st-sec">
      <h4>危险操作</h4>
      <div class="st-row danger">
        <div><div class="st-name" style="color:var(--red-lt)">退出程序</div>
          <div class="st-desc">结束进程，托盘与监听一并停止</div></div>
        <button class="btn danger" id="stQuit">退出</button>
      </div>
    </div>

    <div class="st-sec">
      <h4>关于</h4>
      <div class="st-about">
        <img src="/icon-64.png" alt="群聊守护" width="56" height="56">
        <div>
          <b>群聊守护</b>
          <span>GroupTrace · 微信群成员变化监控</span>
          <span class="num">版本 ${esc(s.version || '—')}</span>
        </div>
      </div>
    </div>`;

  const st = (id) => document.getElementById(id);
  if (st('stNotify')) st('stNotify').onclick = () => {
    document.getElementById('btnNotify').click();
    setTimeout(renderSettingsPage, 400);
  };
  if (st('stAutostart')) st('stAutostart').onclick = async () => {
    const btn = st('stAutostart');
    const next = !state.autostart;
    btn.disabled = true;
    try {
      const r = await api('/api/autostart?on=' + (next ? '1' : '0'));
      state.autostart = !!r.enabled;
      toast(r.msg || (r.enabled ? '已开启开机自启' : '已关闭开机自启'),
            r.ok ? 'ok' : 'err');
    } catch (e) {
      toast('自启设置失败：' + e.message, 'err');
    } finally {
      btn.disabled = false;
      renderSettingsPage();
    }
  };
  if (st('stRecall')) st('stRecall').onclick = () => {
    document.getElementById('btnRecall').click();
    setTimeout(renderSettingsPage, 400);
  };
  const stThemePick = st('stThemePick');
  if (stThemePick) {
    stThemePick.onclick = (e) => {
      const btn = e.target.closest('.tp-btn');
      if (!btn || btn.classList.contains('on')) return;
      applyTheme(btn.dataset.t);
      stThemePick.querySelectorAll('.tp-btn').forEach((b) =>
        b.classList.toggle('on', b === btn));
      toast(btn.dataset.t === 'system' ? '已跟随系统主题' : '已切换主题', 'ok');
    };
  }
  if (st('stQuit')) st('stQuit').onclick = (e) => {
    const btn = e.currentTarget;
    if (btn.dataset.armed === '1') {
      withBusy(btn, async () => {
        const r = await api('/api/shutdown');
        if (r.ok) {
          document.body.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100vh;color:#888;font-family:system-ui">程序已退出</div>';
        }
      }, { errText: '退出失败' });
      return;
    }
    // 两段式确认（避免原生 confirm 破坏视觉）
    btn.dataset.armed = '1';
    btn.textContent = '确认退出？';
    btn.style.filter = 'brightness(1.2)';
    setTimeout(() => {
      btn.dataset.armed = '0';
      btn.textContent = '退出';
      btn.style.filter = '';
    }, 3000);
  };
}

/* ───────── 5. 账号与服务 ───────── */
function renderAccountPage() {
  const body = document.getElementById('pageBody');
  const actions = document.getElementById('pageActions');
  if (!body) return;
  actions.innerHTML = '';

  const s = state.status || {};
  const wx = s.wx || {};
  const st = state.stats || {};
  const login = !!s.login;
  const running = !!s.running;

  body.innerHTML = `
    <div class="acc-grid">
      <div class="acc-card">
        <h4>微信账号</h4>
        <div class="acc-wx">
          <img src="/icon-64.png" width="44" height="44" alt="">
          <div>
            <b>${esc(wx.nickname || '未连接')}</b>
            <code>${esc(wx.wxid || '—')}</code>
          </div>
          <span class="pill ${login ? '' : 'err'}" style="margin-left:auto">
            <span class="dot ${login ? 'ok' : 'err'}"></span>${login ? '已连接' : '离线'}
          </span>
        </div>
        <div class="acc-kv"><span>微信版本</span><b class="num">${esc(wx.version || '—')}</b></div>
        <div class="acc-kv"><span>客户端模式</span><b>${esc(wx.mode || '4.x 本地库')}</b></div>
      </div>

      <div class="acc-card">
        <h4>监听服务</h4>
        <div class="acc-kv"><span>运行状态</span>
          <b style="color:${running ? 'var(--green-lt)' : 'var(--red-lt)'}">${running ? '运行中' : '已停止'}</b></div>
        <div class="acc-kv"><span>已运行</span><b class="num">${fmtUptime(s.uptime || 0)}</b></div>
        <div class="acc-kv"><span>消息流</span>
          <b style="color:${s.msg_stream ? 'var(--green-lt)' : 'var(--orange-lt)'}">
            ${s.msg_stream ? `监听中 · ${s.msg_targets || 0} 个群` : '未启动'}
          </b></div>
        <div class="acc-kv"><span>撤回监听</span>
          <b style="color:${s.recall_monitoring ? 'var(--green-lt)' : 'var(--text-3)'}">
            ${s.recall_monitoring ? '已开启' : '已关闭'}
          </b></div>
        <div class="acc-kv"><span>轮询间隔</span><b class="num">${s.poll_interval || '—'} 秒</b></div>
        <div class="acc-kv"><span>事件驱动</span><b>${s.event_driven ? '开启' : '关闭'}</b></div>
        <div class="acc-kv"><span>最近同步</span>
          <b>${s.last_poll_at ? (relTime(s.last_poll_at) || '刚刚') : '—'}</b></div>
        <p class="nt-hint" style="margin-top:8px">
          消息流只捕获<strong>启动之后</strong>的新系统消息（退群/被踢/撤回），
          并额外回溯最近 30 分钟。更早的历史不会补报。
        </p>
      </div>

      <div class="acc-card">
        <h4>数据概况</h4>
        <div class="acc-kv"><span>监控群聊</span><b class="num">${st.rooms || 0}</b></div>
        <div class="acc-kv"><span>覆盖成员</span><b class="num">${st.members || 0}</b></div>
        <div class="acc-kv"><span>事件总数</span><b class="num">${st.total || 0}</b></div>
        <div class="acc-kv"><span>今日事件</span><b class="num">${st.today_all || 0}</b></div>
        <div class="acc-kv"><span>近 7 日退群</span><b class="num">${st.week_exit || 0}</b></div>
      </div>

      <div class="acc-card">
        <h4>服务操作</h4>
        <button class="btn primary" id="accRefresh" style="width:100%;margin-bottom:8px">立即刷新成员</button>
        <button class="btn" id="accRooms" style="width:100%">管理监控群</button>
        <p class="nt-hint" style="margin-top:10px">
          监听服务由独立进程运行，停止后需重启程序才能恢复。
        </p>
      </div>
    </div>`;

  const ar = document.getElementById('accRefresh');
  if (ar) ar.onclick = (e) => withBusy(e.currentTarget,
    () => document.getElementById('btnRefresh').click(), { quiet: true });
  const ao = document.getElementById('accRooms');
  if (ao) ao.onclick = () => {
    switchPage('manage');
    document.querySelectorAll('.nav-item').forEach((b) =>
      b.classList.toggle('active', b.dataset.page === 'manage'));
  };
}

  boot();
})();
