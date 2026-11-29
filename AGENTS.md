# AGENTS.md · 改这个仓库之前先读

这是 **dsh-memory-palace**（记忆宫殿 agent-only 版）：给 agent 用的长期记忆。
数据流是 `原料 → 情节 → 事件卡 → 观察/事实/关系 → 向量 → 主题卡 → 事项卡 → 人物图`，
检索走 MCP 三个只读工具（`memory_recall` / `memory_status` / `memory_person`）。

## 铁律（改代码前先确认你没有违反）

1. **数据只增不删。** 去重/重建只把旧数据标 `superseded`（或 `archived`），绝不 `DELETE`。
2. **卡片合并必须记 `dup_of`**，指向留存卡；检索靠 `palace/redirects.py` 沿它跳。
   不写 `dup_of` 的 superseded 是“半死状态”，会让重定向断链。
3. **不写死任何作者机器路径。** 数据目录只认 `PALACE_HOME`；没有它时 `db.connect()` 拒绝建库，这是故意的。
4. **所有进程必须带 `PALACE_HOME`**（MCP、`palace.web`、任何 spawn `python -m palace.cli` 的脚本）。
   常驻脚本要在 `os.environ` 里 setdefault，不能只放在 Python 变量里。
5. **迁移只增不改**：新迁移放 `palace/migrations/NNNN_名字.sql`，编号递增；
   同时把 `palace/config.py` 的 `SCHEMA_VERSION` +1，并在 `CHANGELOG.md` 说明。
6. **MCP 只读**：`mcp_server` 不写库；写库只能走 CLI。
7. **失败要明说**：缺 key、缺向量、连错库、降级路由，一律写进返回值/日志，不许静默。

## 目录

```
palace/               核心代码（唯一来源）
  config.py           路径与默认值（唯一的默认值来源）；settings.json 存模型地址/模型名
  providers.py        国内模型预设（对话 + 向量），quickstart 用
  quickstart.py       小白向导（终端）+ perform_install（窗口版共用）
  quickstart_gui.py   安装向导窗口（tkinter，无额外依赖）
  inbox.py            把 collect 插件的 jsonl 本子落成原料（同机直写，不用中转站）
  db.py               连接与迁移；create=True 才允许建库
  mcp_server.py       MCP 三个工具
  search_v3.py        多路召回 + 候选内排序 + 扩散（走 redirects 解析）
  redirects.py        dup_of 链解析（防环、限跳数）
  dedupe.py           观察/事实/卡片去重（卡片写 dup_of）
  cards.py            成卡：切事件 → 三道闸 → 写 cards
  eventcut.py         事件切分（LLM）
  eventfilter.py      三道闸（LLM）
  topics.py           主题卡（话题来自 data/topics.json）
  matters.py          事项卡全量建
  mattersdaily.py     事项增量
  persongraph.py      人物图（别名来自 data/people.json）
  embed.py/embedcards.py  向量（可选 numpy）
  migrations/*.sql    迁移（必须跟包走）
migrations 在 palace/ 里，不在包根——wheel 装出来只有这份。
tests/                pytest（13 个用例，conftest 提供隔离 PALACE_HOME）
scripts/build.py      一键出 wheel + sdist + npm tgz
media/icon.svg        市场图标
```

## 常用命令

```bash
pip install -e .                         # 开发安装
python -m pytest tests -q                # 测试（13 passed 是基线）
python scripts/build.py                  # 出三件产物到 dist/
PALACE_HOME=/tmp/x python -m palace.cli setup   # 空目录跑一遍，验证迁移完整
```

## 改完必须自查

- `python -m pytest tests -q` 全过
- `PALACE_HOME=$(mktemp -d) python -m palace.cli setup` 能从零建库（schema 到最新）
- `python scripts/build.py` 能出产物，且 wheel 里有 `palace/migrations/*.sql`
- 没装 numpy 时 `python -m palace.mcp_server` 仍能启动（可选依赖不能变成硬依赖）

## 已知边界

- 卡片去重只按标题判（同段 ≥0.90 / 跨段 7 天内 ≥0.85），不比正文。
- 关系层只认“主人”和“自己”两个人；其他人靠人物图与关系卡。
- 主题卡质量取决于 `about_topic` 边；图没建好时退回关键词，必须命中话题名。
