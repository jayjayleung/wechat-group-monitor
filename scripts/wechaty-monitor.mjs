/**
 * wechaty 版微信群成员变动监控（替代实现，跨平台）。
 *
 * 适用：已有 wechaty puppet token（puppet-service / padlocal 等），或跑在 Linux/macOS。
 * 依赖：node >= 18（内置 fetch）
 *
 *   npm i wechaty
 *   WECHATY_PUPPET=wechaty-puppet-wechat4u node scripts/wechaty-monitor.mjs
 *
 * 环境变量：
 *   WECHATY_PUPPET        puppet 名，默认 wechaty-puppet-wechat4u
 *   WECHATY_PUPPET_TOKEN  puppet-service 的 token
 *   WXMON_ROOMS           逗号分隔的群名（留空=全部群）
 *   WXMON_WEBHOOK         飞书/企微/钉钉 webhook 或自建地址
 *   WXMON_WEBHOOK_TYPE    feishu | wecom | dingtalk | plain，默认 plain
 *   WXMON_POLL_SEC        成员全量 diff 间隔，默认 300，0 关闭
 *   WXMON_DEDUP_SEC       去抖窗口，默认 120
 */
import { WechatyBuilder } from 'wechaty'

const ENV = process.env
const ROOMS = (ENV.WXMON_ROOMS || '').split(',').map((s) => s.trim()).filter(Boolean)
const WEBHOOK = ENV.WXMON_WEBHOOK || ''
const HOOK_TYPE = (ENV.WXMON_WEBHOOK_TYPE || 'plain').toLowerCase()
const POLL_SEC = Number(ENV.WXMON_POLL_SEC ?? 300)
const DEDUP_SEC = Number(ENV.WXMON_DEDUP_SEC ?? 120)

/** 去抖：key = room|person|action */
const seen = new Map()

function dedup(key) {
  const now = Date.now()
  const last = seen.get(key) || 0
  if (now - last < DEDUP_SEC * 1000) return false
  seen.set(key, now)
  // 顺手清理过期项，避免长跑内存增长
  if (seen.size > 5000) {
    for (const [k, v] of seen) if (now - v > DEDUP_SEC * 1000 * 2) seen.delete(k)
  }
  return true
}

const LABEL = {
  leave: '主动退群',
  kick: '被移出群聊',
  join: '加入群聊',
  self_leave: '机器人所在群已退出',
}
const ICON = { leave: '🚪', kick: '👢', join: '✅', self_leave: '⚠️' }

function formatText(ev) {
  const ts = new Date(ev.ts).toLocaleString('zh-CN', { hour12: false })
  const lines = [
    `${ICON[ev.action] || 'ℹ️'} 【${LABEL[ev.action] || ev.action}】`,
    `群聊：${ev.roomName}`,
    `成员：${ev.name}${ev.wxid ? `（${ev.wxid}）` : ''}`,
  ]
  if (ev.operator && ev.operator !== ev.name) lines.push(`操作人：${ev.operator}`)
  lines.push(`时间：${ts}`)
  if (ev.source === 'poll') lines.push('来源：成员列表轮询兜底')
  return lines.join('\n')
}

async function push(ev) {
  const text = formatText(ev)
  console.log('\n' + text)
  if (!WEBHOOK) return

  let body
  switch (HOOK_TYPE) {
    case 'feishu':
      body = { msg_type: 'text', content: { text } }
      break
    case 'wecom':
      body = { msgtype: 'text', text: { content: text } }
      break
    case 'dingtalk':
      body = { msgtype: 'text', text: { content: text } }
      break
    default:
      body = { text, event: ev }
  }
  try {
    const r = await fetch(WEBHOOK, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!r.ok) console.error(`[wxmon] webhook ${r.status}: ${(await r.text()).slice(0, 200)}`)
  } catch (e) {
    console.error('[wxmon] webhook 失败:', e.message)
  }
}

async function emit(ev) {
  if (!dedup(`${ev.roomId}|${ev.wxid || ev.name}|${ev.action}`)) return
  await push(ev)
}

async function roomName(room) {
  try {
    return (await room.topic()) || room.id
  } catch {
    return room.id
  }
}

function wanted(name) {
  if (!ROOMS.length) return true
  return ROOMS.some((r) => name === r || name.includes(r))
}

/** 群成员快照：roomId -> Map(wxid -> name) */
const snapshots = new Map()

async function snapshot(room) {
  const members = await room.memberAll()
  const map = new Map()
  for (const c of members) map.set(c.id, c.name() || '')
  return map
}

const bot = WechatyBuilder.build({
  name: 'wxmon',
  puppet: ENV.WECHATY_PUPPET || 'wechaty-puppet-wechat4u',
  puppetOptions: ENV.WECHATY_PUPPET_TOKEN ? { token: ENV.WECHATY_PUPPET_TOKEN } : {},
})

bot.on('scan', (qrcode, status) => {
  console.log(`[wxmon] 扫码登录 status=${status}\nhttps://wechaty.js.org/qrcode/${encodeURIComponent(qrcode)}`)
})

bot.on('login', (user) => console.log(`[wxmon] 已登录: ${user.name()}`))

bot.on('logout', (user) => console.log(`[wxmon] 已登出: ${user.name()}`))

// 主要事件：有人离开（主动退群或被踢）
bot.on('room-leave', async (room, leaverList, remover) => {
  const name = await roomName(room)
  if (!wanted(name)) return
  const operator = remover ? remover.name?.() : null
  const members = await snapshot(room).catch(() => new Map())
  snapshots.set(room.id, members)

  for (const leaver of leaverList) {
    if (!dedup(`${room.id}|${leaver.id}|leave`)) continue
    const isKick = !!remover
    await emit({
      ts: Date.now(),
      roomId: room.id,
      roomName: name,
      action: isKick ? 'kick' : 'leave',
      wxid: leaver.id,
      name: leaver.name() || leaver.id,
      operator,
      source: 'event',
    })
  }
})

bot.on('room-join', async (room, inviteeList, inviter) => {
  const name = await roomName(room)
  if (!wanted(name)) return
  if (!dedup(`${room.id}|join|${inviteeList.length}`)) return
  for (const invitee of inviteeList) {
    await emit({
      ts: Date.now(),
      roomId: room.id,
      roomName: name,
      action: 'join',
      wxid: invitee.id,
      name: invitee.name() || invitee.id,
      operator: inviter ? inviter.name?.() : null,
      source: 'event',
    })
  }
})

// 兜底：定时全量 diff（wechaty 的 room-leave 在部分 puppet 下不触发）
async function pollOnce() {
  const rooms = await bot.Room.findAll()
  for (const room of rooms) {
    const name = await roomName(room)
    if (!wanted(name)) continue
    let cur
    try {
      cur = await snapshot(room)
    } catch {
      continue
    }
    const prev = snapshots.get(room.id)
    snapshots.set(room.id, cur)
    if (!prev) continue
    for (const [wxid, nick] of prev) {
      if (!cur.has(wxid)) {
        await emit({
          ts: Date.now(), roomId: room.id, roomName: name,
          action: 'leave', wxid, name: nick, source: 'poll',
        })
      }
    }
  }
}

if (POLL_SEC > 0) {
  setInterval(() => pollOnce().catch((e) => console.error('[wxmon] 轮询失败:', e.message)), POLL_SEC * 1000)
}

bot.on('error', (e) => console.error('[wxmon] error:', e.message))

bot.start().catch((e) => {
  console.error('[wxmon] 启动失败:', e)
  process.exit(1)
})

process.on('SIGINT', async () => {
  console.log('\n[wxmon] 停止中…')
  await bot.stop()
  process.exit(0)
})
