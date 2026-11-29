# v0.1.13 · 首个可发布版本

给 agent 用的长期记忆：原文哈希链 + 带出处的事件卡 + 本地检索。装好之后只需要准备三样东西
（模型 key、向量方式、存放目录），其余全部自动。

## 装

**图形向导（推荐给不懂电脑的人）**

```bash
python -m palace.cli quickstart --gui
```

弹出「记忆宫殿 · 安装向导」窗口：选厂家 → 粘 key（带「测试连接」按钮）→ 选向量 → 选目录 → 开始安装。
装的过程有进度条和日志，完成后提示重开 DSH。窗口会自己脱开控制台，关掉黑窗口不会影响它。

**装进 DSH 之后**：插件会自动弹一次安装向导（只弹一次；`PALACE_NO_WIZARD=1` 可关）。

```bash
python -m palace.cli quickstart
```

**或者从发布附件装**

```bash
python -m pip install palace_memory-0.1.13-py3-none-any.whl
```

## 这一版能干什么

- 原料层：每条对话落盘、SHA-256 哈希链、只增不删
- 事件卡：切事件 → 三道闸 → 带 `quote` 和指回原文的 `raw_ref`
- 多路检索：关键词 FTS / 语义向量 / 时间 / 人物，候选内排序，带 `diag` 说明降级
- 观察 / 事实 / 关系 / 主题卡 / 事项卡 / 人物图
- 合并重定向：被去重折掉的卡，检索时沿 `dup_of` 跳到现行版
- 一条命令跑完：`palace daily`（收件箱 → 切片 → 成卡 → 观察 → 事实 → 去重 → 关系 → 向量 → 主题 → 事项 → 人物）

## 安装时自动做的事

建目录、建库、跑完 11 个迁移、写 `data/settings.json`、注册每日 03:00 任务
（任务名 `PalaceMemoryDaily`，自带 `PALACE_HOME` 的启动脚本）、采集插件自动挂载。

**采集不需要中转站、不需要第二个常驻进程**：插件把对话写进 `data/collector-outbox/*.jsonl`，
`palace daily` 的第一步会幂等落成原料。

## 验证

- 干净 venv、无 numpy、无 key：`pip install .` → `setup`（schema v11、26 张表、完整性 ok）→
  `python -m palace.mcp_server` 返回 rc=0、stdout 全 JSON、三工具齐
- `pytest tests -q` → 13 passed
- 图形向导：能从 `python.exe` 自动脱壳成 `pythonw.exe`；关掉启动它的 cmd 窗口，向导仍存活（实测）
- 三个产物里 `.pyc` 数量为 0；隐私扫描（含包内全部文件）0 命中

## 已知限制

- 卡片去重只按标题判（同段 ≥0.90 / 跨段 7 天内 ≥0.85），标题改写过可能接不上，会被明确归档
- 关系层只覆盖“主人 / 自己”；其他人物靠人物图与关系卡
- 单用户假设；按本机时区算“今天”
- 没有浏览器界面（只给 agent 用）
- 模型预设里的模型名可能随厂商更新而过时，改 `data/settings.json` 即可
