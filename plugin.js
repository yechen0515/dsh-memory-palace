/**
 * 记忆宫殿 · Host 插件
 *
 * 为什么需要它：bundle patch 里的 YAML 不能写死路径，也不好做"Python 在不在"的预检。
 * 这个文件用 import.meta.url 找到包目录，运行时拼出绝对路径再注册 MCP。
 *
 * 2026-11-29：加了首启检查。装完插件如果还没配过（没有 settings.json / 没有 key），
 * 自动拉起安装向导窗口——否则用户装完只会得到三个空工具，根本不知道还要配置。
 */
import { existsSync, mkdirSync, writeFileSync } from 'node:fs'
import { spawn } from 'node:child_process'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'palace-host'

const here = dirname(fileURLToPath(import.meta.url))

/** 包目录 = 这个文件所在目录；数据目录默认放 DSH 家目录下的 palace。 */
function paths(ctx) {
  const pkgDir = here
  const dshHome = process.env.DSH_HOME || join(process.env.USERPROFILE || process.env.HOME || '.', '.dsh')
  const dataDir = process.env.PALACE_HOME || join(dshHome, 'palace')
  return { pkgDir, dataDir }
}

/** 用无控制台的 pythonw 打开向导，只开一次。 */
function maybeOpenWizard(ctx, pkgDir, dataDir, py) {
  if (process.env.PALACE_NO_WIZARD === '1') return
  const marker = join(dataDir, '.wizard-opened')
  const configured =
    existsSync(join(dataDir, 'data', 'settings.json')) || existsSync(join(dataDir, 'data', 'llm_key.txt'))
  if (configured || existsSync(marker)) return

  if (process.platform !== 'win32') {
    ctx.logger?.info?.('[palace] 还没配置：运行 `python -m palace.cli quickstart` 完成设置')
    return
  }

  try {
    mkdirSync(dataDir, { recursive: true })
    writeFileSync(marker, new Date().toISOString(), 'utf8')
    const pyw = /python\.exe$/i.test(py) ? py.replace(/python\.exe$/i, 'pythonw.exe') : py
    const child = spawn(pyw, ['-m', 'palace.cli', 'quickstart', '--gui'], {
      cwd: pkgDir,
      detached: true,
      stdio: 'ignore',
      env: { ...process.env, PYTHONPATH: pkgDir, PALACE_HOME: dataDir },
    })
    child.unref()
    ctx.logger?.info?.('[palace] 首次运行：已打开安装向导（关掉也不影响，配置文件在 data/）')
  } catch (e) {
    ctx.logger?.warn?.(`[palace] 打开安装向导失败：${e && e.message}。可手动跑 palace quickstart --gui`)
  }
}

export function apply(ctx) {
  const { pkgDir, dataDir } = paths(ctx)
  const py = process.env.PALACE_PYTHON || (process.platform === 'win32' ? 'python' : 'python3')

  ctx.logger?.info?.(`[palace] code=${pkgDir} data=${dataDir} python=${py}`)
  if (!existsSync(join(pkgDir, 'palace', 'mcp_server.py'))) {
    ctx.logger?.error?.('[palace] 包里缺少 palace/mcp_server.py，插件不会工作')
    return
  }

  ctx.plugin('@deepseek-ai/dsh-mcp-client', {
    serverName: 'palace',
    transport: 'stdio',
    command: py,
    args: ['-m', 'palace.mcp_server'],
    cwd: pkgDir,
    env: {
      PYTHONIOENCODING: 'utf-8',
      PALACE_HOME: dataDir,
      PYTHONPATH: pkgDir,
    },
    failOnStartupError: true,
    startupTimeoutMs: 30000,
    toolCallTimeoutMs: 30000,
    reconnect: { enabled: true, initialDelayMs: 1000, maxDelayMs: 30000, maxAttempts: 5 },
  })

  ctx.logger?.info?.('[palace] MCP 已注册：memory_recall / memory_status / memory_person')
  maybeOpenWizard(ctx, pkgDir, dataDir, py)
}
