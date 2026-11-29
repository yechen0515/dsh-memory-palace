/**
 * 记忆宫殿 · DSH 采集端（进程内）
 *
 * 订阅 DSH 的 `session/event`：每一条用户 / 助手消息一出现就入队，
 * 1 秒内 POST 到记忆宫殿的中转站（relay）。不写 DSH 数据、不改会话。
 *
 * 对齐蓝图 v2：
 *   D06 实时追加   —— 消息级，不是回合级
 *   3.2 envelope  —— session_id/name/turn/speaker/content/produced_at/content_hash
 *   3.3 补传      —— **本地本子（磁盘）+ 失败重试；中转按 content_hash 去重**
 *   D01 一个库一个 AI —— 可选：按 cwd 判归属（不配就全进 default）
 *
 * 2026-11-23 采集本子（定稿）：
 *   收到消息 → ①先写本子（磁盘，$PALACE_HOME/data/collector-outbox）
 *            → ②再推送 → ③成功才打勾
 *   DSH 重启 → 读本子未打勾的 → 补推
 *   这样「DSH 崩溃 / 重启」不再丢还没推出去的消息。
 */

import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, statSync, unlinkSync } from 'node:fs'
import { createHash, randomUUID } from 'node:crypto'
import { join } from 'node:path'

const DSH_HOME = process.env.DSH_HOME || join(process.env.USERPROFILE || process.env.HOME || '.', '.dsh')
const PALACE_HOME = process.env.PALACE_HOME || join(DSH_HOME, 'palace')

const DEFAULTS = {
  relayUrl: 'http://127.0.0.1:8765',
  machineFile: join(PALACE_HOME, 'data', 'machine.json'),
  tokenFile: join(PALACE_HOME, 'data', 'relay_token.txt'),
  projCacheDir: join(DSH_HOME, 'storages', 'session_projcache', 'sessions'),
  // 采集本子：放数据目录下，DSH 重启后从这里补推
  journalDir: join(PALACE_HOME, 'data', 'collector-outbox'),
  journalKeepDays: 7,      // 打过勾的保留天数
  journalMaxMB: 500,       // 目录上限告警
  recoverStaleMs: 120000,  // 文件超过 2 分钟没动 = 可能是旧进程的，可恢复
  // 直写：消息只落本子（jsonl），由 Python 侧 `palace inbox` 落成原料。
  // 同机使用不需要中转站，也不需要第二个常驻进程。多机共享才把它设成 false 走 relay。
  direct: true,
  pushTimeoutMs: 5000,     // 2026-11-24：推送超时（见 flush）
  // 分库：默认不分，全部进 default。要"一个 AI 一个库"就自己填 ownerByCwd，
  // 例如 { '.work': 'work' } 表示 cwd 里含 .work 的会话归 work 库。
  ownerByCwd: {},
  defaultOwner: 'default',
  skipCwdContains: [],
  skipTitlePrefixes: ['你是代码审查员'],
  minChars: 1,
}

const metaCache = new Map()

/** 按 cwd 判这份记忆该进哪个库（D01：一个库一个 AI）。 */
function ownerOf(cwd, cfg) {
  for (const [needle, owner] of Object.entries(cfg.ownerByCwd || {})) {
    if (String(cwd || '').includes(needle)) return owner
  }
  return cfg.defaultOwner || 'default'
}

/** 事件里的 session 对象不带 cwd/title，去 projcache 里取（带缓存）。 */
function sessionMeta(sid, cacheDir) {
  if (metaCache.has(sid)) return metaCache.get(sid)
  let meta = { cwd: '', title: '' }
  try {
    const doc = JSON.parse(readFileSync(`${cacheDir}\\${sid}.json`, 'utf8'))
    meta = {
      cwd: String(doc?.record?.identity?.cwd || ''),
      title: String(doc?.record?.rows?.title?.val || ''),
    }
  } catch {
    /* 读不到就当没有，靠调用方兜底 */
  }
  metaCache.set(sid, meta)
  return meta
}

function textOfContent(content) {
  if (typeof content === 'string') return content.trim()
  if (Array.isArray(content)) {
    return content
      .filter((p) => p && p.type === 'text' && typeof p.text === 'string')
      .map((p) => p.text)
      .join('\n')
      .trim()
  }
  return ''
}

/** 与 palace.raw.entry_hash 对齐：sha256(session_id|turn|speaker|produced_at|content)[:32] */
function entryHash(sessionId, turn, speaker, producedAt, content) {
  return createHash('sha256')
    .update(`${sessionId}|${turn}|${speaker}|${producedAt}|${content}`, 'utf8')
    .digest('hex')
    .slice(0, 32)
}

function sleepSync(ms) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    /* 忙等，只在 append 重试时用，最多 1.6 秒 */
  }
}

export function apply(ctx, config = {}) {
  const cfg = { ...DEFAULTS, ...(config || {}) }
  if (cfg.enabled === false) return

  const log = (level, msg) => {
    try {
      const fn = ctx.logger && ctx.logger[level]
      if (typeof fn === 'function') fn.call(ctx.logger, `[palace-collect] ${msg}`)
    } catch {
      /* 日志失败不影响主流程 */
    }
  }

  const queue = []
  const turns = new Map()
  const names = new Map()
  let machine = null
  let token = ''
  let sending = false
  let journalSeq = 0
  let journalFails = 0

  const today = () => new Date().toISOString().slice(0, 10)
  const journalPath = () => join(cfg.journalDir, `outbox-${today()}-${process.pid}.jsonl`)
  const ackedPathOf = (jsonlPath) => jsonlPath.replace(/\.jsonl$/, '.acked')

  // ── 本子：写 ─────────────────────────────────────────
  /** 追加一行到本子，重试 3 次（100ms / 500ms / 1s）。返回是否成功。 */
  function writeJournal(env) {
    journalSeq += 1
    const rec = {
      seq: journalSeq,
      session_id: env.session_id,
      session_name: env.session_name,
      turn: env.turn,
      speaker: env.speaker,
      owner: env.owner,
      content: env.content,
      produced_at: env.produced_at,
      content_hash: env.content_hash,
    }
    // 2026-11-24：原 [100, 500, 1000]，最坏每条消息忙等 1.6 秒、把主线程整个卡住。
    // 磁盘/杀软锁一般要么立刻过、要么几十毫秒过；缩到 [20, 60, 120]（最坏 200ms）。
    const delays = [20, 60, 120]
    for (let i = 0; i < 3; i++) {
      try {
        mkdirSync(cfg.journalDir, { recursive: true })
        appendFileSync(journalPath(), JSON.stringify(rec) + '\n', 'utf8')
        if (journalFails) {
          log('info', '本子写入恢复')
          journalFails = 0
        }
        return true
      } catch (err) {
        journalFails += 1
        if (i < 2) sleepSync(delays[i])
        else log('warn', `本子写失败（已重试 3 次，丢这条）：${err && err.message}`)
      }
    }
    return false
  }

  /** 打勾：把 seq 追加到 acked 文件（支持补推旧文件里的记录）。 */
  function ackSeq(seq, jsonlPath) {
    try {
      appendFileSync(ackedPathOf(jsonlPath || journalPath()), seq + '\n', 'utf8')
    } catch (err) {
      log('warn', `打勾失败：${err && err.message}`)
    }
  }

  // ── 本子：恢复（DSH 重启后补推） ──────────────────────
  function recover() {
    let restored = 0
    try {
      if (!existsSync(cfg.journalDir)) return 0
      const now = Date.now()
      for (const name of readdirSync(cfg.journalDir)) {
        if (!name.endsWith('.jsonl')) continue
        const file = join(cfg.journalDir, name)
        // 刚改过的文件可能是另一个还活着的 DSH 进程，不动它
        try {
          if (now - statSync(file).mtimeMs < cfg.recoverStaleMs) continue
        } catch {
          continue
        }
        const acked = new Set()
        try {
          for (const line of readFileSync(ackedPathOf(file), 'utf8').split('\n')) {
            const n = parseInt(line.trim(), 10)
            if (Number.isFinite(n)) acked.add(n)
          }
        } catch {
          /* 没有 acked 文件 = 全都没打勾 */
        }
        let lines = []
        try {
          lines = readFileSync(file, 'utf8').split('\n').filter((l) => l.trim())
        } catch {
          continue
        }
        for (const line of lines) {
          try {
            const rec = JSON.parse(line)
            if (acked.has(rec.seq)) continue
            queue.push({
              id: randomUUID().replace(/-/g, ''),
              machine_id: '',
              machine_name: '',
              session_id: rec.session_id,
              session_name: rec.session_name,
              turn: rec.turn || 0,
              speaker: rec.speaker,
              owner: rec.owner || cfg.defaultOwner,
              content: rec.content,
              produced_at: rec.produced_at,
              content_hash: rec.content_hash,
              mode: 'normal',
              _journal: file,   // 补推成功后按原文件打勾
              _seq: rec.seq,
            })
            restored += 1
          } catch {
            /* 坏行跳过 */
          }
        }
      }
    } catch (err) {
      log('warn', `本子恢复失败：${err && err.message}`)
    }
    if (restored) log('info', `从本子恢复 ${restored} 条未送达消息`)
    return restored
  }

  // ── 本子：清理（打过勾的超过 7 天删掉） ────────────────
  function cleanup() {
    try {
      if (!existsSync(cfg.journalDir)) return
      const cutoff = Date.now() - cfg.journalKeepDays * 86400000
      let total = 0
      for (const name of readdirSync(cfg.journalDir)) {
        const file = join(cfg.journalDir, name)
        try {
          const st = statSync(file)
          total += st.size
          if (st.mtimeMs < cutoff) {
            unlinkSync(file)
            log('info', `清理本子：${name}`)
          }
        } catch {
          /* 单个文件失败不影响别的 */
        }
      }
      if (total > cfg.journalMaxMB * 1024 * 1024) {
        log('warn', `本子目录超 ${cfg.journalMaxMB} MB（当前 ${(total / 1048576).toFixed(1)} MB）`)
      }
    } catch (err) {
      log('warn', `本子清理失败：${err && err.message}`)
    }
  }

  function loadIdentity() {
    if (!machine) machine = JSON.parse(readFileSync(cfg.machineFile, 'utf8'))
    if (!token) token = readFileSync(cfg.tokenFile, 'utf8').trim()
  }

  function enqueue(session, speaker, turn, content, at, owner) {
    const sid = String((session && session.id) || 'unknown')
    const meta = sessionMeta(sid, cfg.projCacheDir)
    const name =
      meta.title || (session && (session.title || session.name)) || names.get(sid) || `DSH ${sid.slice(-6)}`
    if ((cfg.skipTitlePrefixes || []).some((p) => String(name).startsWith(p))) return
    names.set(sid, name)
    const text = (content || '').trim().replace(/\r\n?/g, '\n')
    if (!text || text.length < (cfg.minChars || 1)) return
    const producedAt = Math.floor((at || Date.now()) / 1000)
    const t = Number.isFinite(turn) ? turn : turns.get(sid) || 0
    const env = {
      id: randomUUID().replace(/-/g, ''),
      machine_id: '',
      machine_name: '',
      session_id: sid,
      session_name: name,
      turn: t,
      speaker,
      owner: owner || cfg.defaultOwner || 'default',
      content: text,
      produced_at: producedAt,
      content_hash: entryHash(sid, t, speaker, producedAt, text),
      mode: 'normal',
    }
    // ① 先写本子（同步）——写不进去就丢这条，但会告警
    if (!writeJournal(env)) {
      log('warn', `本子写不进去，丢弃：${name} · ${text.slice(0, 30)}`)
      return
    }
    // ② 再进推送队列
    queue.push({ ...env, _journal: journalPath(), _seq: journalSeq })
    if (queue.length > 5000) queue.shift()
  }

  async function flush() {
    if (sending || queue.length === 0) return
    sending = true
    try {
      if (cfg.direct) {
        // 直写模式：消息已经在 ② 里落进本子了，Python 侧会读走。
        // 这里只负责把队列清空、打个勾，不去碰中转站（没有中转站也不报错）。
        const batch = queue.splice(0, queue.length)
        for (const env of batch) {
          if (env._seq) ackSeq(env._seq, env._journal)
        }
        return
      }
      loadIdentity()
      const batch = queue.slice(0, 200)
      for (const env of batch) {
        env.machine_id = machine.id
        env.machine_name = machine.name
      }
      // 2026-11-24：加超时。中转接了连接不回包时，fetch 会一直挂着，
      // sending 永远是 true → 之后再也不推（静默停摆）。5 秒够本机 200 条。
      const res = await fetch(`${String(cfg.relayUrl).replace(/\/$/, '')}/api/relay/push`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ machine_id: machine.id, token, envelopes: batch }),
        signal: AbortSignal.timeout(cfg.pushTimeoutMs),
      })
      const body = await res.json()
      if (body && body.ok) {
        queue.splice(0, batch.length)
        // ③ 成功才打勾
        for (const env of batch) {
          if (env._seq) ackSeq(env._seq, env._journal)
        }
        const acc = (body.accepted_ids || []).length
        const dup = (body.duplicate_ids || []).length
        if (acc || dup) log('info', `采集 ${acc} 条（重复 ${dup}）`)
      } else {
        log('warn', `中转拒绝：${body && body.error}`)
      }
    } catch (err) {
      log('warn', `推送失败，留在队列（${queue.length} 条）：${err && err.message}`)
    } finally {
      sending = false
    }
  }

  ctx.on('session/event', (session, event) => {
    try {
      const sid = String((session && session.id) || 'unknown')
      const meta = sessionMeta(sid, cfg.projCacheDir)
      const cwd = meta.cwd || String((session && session.cwd) || '')
      if ((cfg.skipCwdContains || []).some((s) => cwd.includes(s))) return
      const owner = ownerOf(cwd, cfg)
      const data = (event && event.data) || {}
      const at = (event && event.time) || Date.now()
      switch (event && event.type) {
        case 'turn/start':
          if (Number.isFinite(data.turn)) turns.set(sid, data.turn)
          break
        case 'user/message': {
          const kind = data.source && data.source.kind
          if (kind && kind !== 'user') break
          enqueue(session, 'user', data.turn, textOfContent(data.content), at, owner)
          break
        }
        case 'assistant/message':
          enqueue(session, 'assistant', data.turn, textOfContent(data.message && data.message.content), at, owner)
          break
        default:
          break
      }
    } catch (err) {
      log('warn', `事件处理失败：${err && err.message}`)
    }
  })

  // 启动时：恢复本子里没送出去的 + 清理旧的
  const restored = recover()
  cleanup()

  const timer = setInterval(() => {
    flush().catch(() => {})
  }, 1000)
  if (timer && typeof timer.unref === 'function') timer.unref()

  const cleanupTimer = setInterval(cleanup, 6 * 3600 * 1000)
  if (cleanupTimer && typeof cleanupTimer.unref === 'function') cleanupTimer.unref()

  ctx.on('dispose', () => {
    try {
      clearInterval(timer)
      clearInterval(cleanupTimer)
    } catch {
      /* ignore */
    }
  })

  log(
    'info',
    `已启用：中转 ${cfg.relayUrl}，本子 ${cfg.journalDir}（恢复 ${restored} 条），归属 ${JSON.stringify(cfg.ownerByCwd || {})}`,
  )
}
