# 记忆宫殿

*本项目由本人用自然语言指导 DeepSeek 完成，本人无任何编程能力，全程由DeepSeek实现。*

<p align="center">
  <img src="media/wizard.png" width="620" alt="安装向导">
</p>

**让 AI 记住你。** 对话原文逐条落盘（SHA-256 哈希链），自动精炼成带出处的事件卡，
用三个本地 MCP 工具检索。没有浏览器界面，没有云数据库，只调用你自己配的模型服务。

[![CI](https://github.com/yechen0515/dsh-memory-palace/actions/workflows/ci.yml/badge.svg)](https://github.com/yechen0515/dsh-memory-palace/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

---

## 一眼看懂

![记忆宫殿怎么工作](docs/how-it-works.png)

说过的话存得住 · 变成能查的卡 · 答的时候带原话——**每张卡都能翻回原句**。
## 环境要求

| 项 | 要求 | 说明 |
|---|---|---|
| **Python** | **3.10 或更新**（3.12 推荐） | 安装第一屏要勾选 `Add Python to PATH` |
| SQLite | Python 自带 | 需要 FTS5 全文索引（官方安装包都带） |
| 系统 | Windows / macOS / Linux | Windows 验证最充分 |
| 磁盘 | ≥ 1 GB 空闲 | 每天几十条对话，一年通常几百 MB |
| 网络 | 只在“精炼/向量”时用 | 记忆本身全在本机，不上传 |
| numpy（可选） | 装了就启用向量聚类 | 不装只影响去重聚类，检索照常 |
| jieba（可选） | 装了就启用中文分词 | 不装退化成按字切，仍能搜 |

装之前（或装完后）先体检一次：

```bash
python -m palace.cli doctor        # 查环境
python -m palace.cli doctor --net  # 顺便测精炼/向量服务能不能连上
```

输出逐项标 ✅ / ⚠️ / ❌，每项都写清“怎么补”。**环境不通过时，装也白装**，先过这一关。

## 30 秒上手

装进 DSH → 首次启动自动弹出上面这个窗口 → 填三样 → 完成。

| 步骤 | 你做什么 | 它顺手做了什么 |
|---|---|---|
| 1 | 装插件（或 `pip install`） | 注册三个 MCP 工具 + 采集，不用另起进程 |
| 2 | 在弹出的窗口里选厂家、粘 key | 真发一次请求验证，错了直接说哪里错 |
| 3 | 选向量：云端 / 本地 / 先跳过 | 配语义检索，跳过就退化成关键词 |
| 4 | 选一个文件夹 | 建库、跑完 11 个迁移、注册每天 03:00 整理 |

**不需要改配置文件、不需要手动建库、不需要装第二个插件、不需要起中转站。**

---

## 它解决什么

| 没有它 | 有它 |
|---|---|
| 新会话 = 失忆 | 翻得到上个月说过什么，带原话出处 |
| 聊天记录搜不到 | 关键词 / 语义 / 时间 / 人物 四路召回 |
| 记忆被压缩后不敢信 | 每条结论都能追回原文那一句 |

---

## 三个工具

| 工具 | 作用 | 你会这么问 |
|---|---|---|
| `memory_recall` | 检索记忆（卡片/观察/事实/事项，带出处） | “上次说的那个预算方案是什么来着？” |
| `memory_status` | 库多大、健康不健康 | “你现在记得多少东西？” |
| `memory_person` | 对某个人的认识 | “我妈喜欢什么？” |

---

## 记忆长什么样

一次 `memory_recall` 返回的卡片（脱敏示例）：

```json
{
  "kind": "event",
  "title": "决定把发布推迟一周",
  "quote": "那就下周再发吧，这两天先把文档补齐。",
  "raw_ref": [{"file": "2026-11-20_abc.md", "turn": 12}],
  "score": 0.83,
  "via": "fts+semantic"
}
```

`quote` 是原话，`raw_ref` 指回原文文件的第几轮——**所以它能被核对**，而不是“AI 说它记得”。

---

## 三种装法

| 你是什么人 | 怎么装 |
|---|---|
| **完全不想碰命令行** | 下 `memory-palace-*-bundle.zip` → 解压 → 双击 `install.cmd` |
| 用 DSH | 把 `dsh-memory-palace-*.tgz` 装成插件；首次启动自动弹向导 |
| 想用命令行 | `pip install palace_memory-*-py3-none-any.whl`，然后 `palace quickstart --gui` |
| 想看源码 | 用 `palace_memory-*.tar.gz`，`pip install -e .` |

---

## 常见问题

**要不要联网？**
只有“精炼”和“向量”两步会调用你填的那家模型服务；记忆本身全在本机 SQLite 里。

**贵不贵？**
一天几分钱量级（按各家定价，DeepSeek 最便宜）。不配 key 也能装，只是没有精炼。

**我的对话会被传走吗？**
传给你自己填的模型服务商（和用任何 AI 一样），不经过这个项目。记忆库不出本机。

**数据在哪？我可以删吗？**
在你选的那个文件夹里：`data/*.db` 是库，`data/raw/` 是原文。删了就没了，**记得备份**。

**没装 numpy / jieba 会怎样？**
向量聚类和中文分词降级，关键词检索照常，MCP 三工具照常启动。

**能全部用本地模型吗？**
向量可以（Ollama、llama.cpp、vLLM 等 OpenAI 兼容接口，不要 key）；精炼目前走云端 API。

**它是浏览器里那个记忆宫殿吗？**
不是。这一版只有 agent 能读，没有网页界面——所以它不会被人误点、误删。

---

## 详细配置（每一问到底在问什么）

不喜欢向导，或者想手工控制，用这两条：

```bash
python -m palace.cli quickstart --gui   # 窗口版
python -m palace.cli quickstart         # 终端版
```

### 第 1 样：精炼模型（挑一家，填 key）

“精炼”就是把聊天缩成卡片，按用量收费，一天一般几分钱。内置这些预设，选编号就行：

| 编号 | 厂家 | 默认模型 |
|---|---|---|
| 1 | DeepSeek（推荐） | deepseek-chat |
| 2 | 阿里云百炼（通义千问） | qwen-plus |
| 3 | 智谱 GLM | glm-4-flash |
| 4 | 月之暗面 Kimi | moonshot-v1-8k |
| 5 | 腾讯混元 | hunyuan-turbos-latest |
| 6 | 百度千帆（文心） | ernie-4.5-turbo-128k |
| 7 | MiniMax | MiniMax-Text-01 |
| 8 | 阶跃星辰 Step | step-5-preview |
| 9 | 硅基流动（一个 key 多用） | deepseek-ai/DeepSeek-V3 |

向导里会直接给出**该去哪拿 key** 的网址；填完它会**真的发一次请求验证**，
不通会告诉你原因（key 错 / 模型名错 / 网络不通），不会让你对着报错发呆。
模型名以后过时了，改 `data/settings.json` 里的 `llm.model` 就行。

### 第 2 样：向量（决定“按意思找”准不准）

- **云端**（推荐、最省事）：硅基流动 / 百炼 / 智谱，几家都行，一天几分钱
- **本地/自建**：Ollama、llama.cpp、vLLM 都行——只要它提供 OpenAI 兼容的 `/v1/embeddings`。
  向导会问地址和模型名，**不用 key**。例：装了 Ollama 后先 `ollama pull bge-m3`，
  地址填 `http://127.0.0.1:11434/v1/embeddings`，模型填 `bge-m3`。
- **先跳过**：记忆照样能用，只是只能按关键词搜；以后配好了跑一次 `palace daily` 会补齐向量。

### 第 3 样：放哪

默认 `~/.dsh/palace`（Windows：`C:\Users\你\.dsh\palace`），回车就用默认。
**这个文件夹就是你的全部记忆本体**，别删、要备份。

### 装完怎么用

1. **重开一次 DSH**（关掉再打开），AI 就多出三个工具：
   `memory_recall` / `memory_status` / `memory_person`
2. 之后对话会自动被采集（插件直写，**不需要中转站、不需要第二个进程**），
   每天自动整理一次
3. 想立刻整理：`python -m palace.cli daily`

装完 agent 会多三个工具：

| 工具 | 作用 |
|---|---|
| `memory_recall` | 检索记忆（卡片/观察/事实/事项，带出处） |
| `memory_status` | 库规模与健康 |
| `memory_person` | 对某个人的认识 |

### 采集是怎么工作的（不需要你管）

采集插件（`collect/index.js`）把每条对话原样追加到
`data/collector-outbox/outbox-*.jsonl`，`palace daily` 的第一步（`palace inbox`）
把它们落成带哈希链的原料文件，再切片、成卡。

**同机使用没有中转站、没有第二个常驻进程。** 只有多台机器共享一个库时，
才需要把 `cordis.patch.yml` 里 `collect` 的 `direct` 改成 `false` 并起 `palace web`。

---

## 数据放哪

```
PALACE_HOME/data/
  <owner>.db          库
  raw/<owner>/        pending / refined 原料
  people.json         人物别名表（可选，人物图用）
  topics.json         话题表（可选，主题卡/事项卡用）
  backups/            快照
  logs/               日志
  first-run.txt       首启口令（抄完就删）
  llm_key.txt         LLM key（可选）
  embed_key.txt       向量 key（可选）
```

话题表 `data/topics.json`（不给就没有主题卡/事项卡，其他层照常）：

```json
{
  "装修": ["装修", "瓷砖", "水电"],
  "换车": ["换车", "二手车", "预算"]
}
```

键是话题名，值是命中关键词（命中事件卡的标题/正文就归到这个话题）。
这是**你自己的话题**，代码里不写死任何一个。

人物别名表 `data/people.json`（不给也能跑，只是没有人物图）：

```json
{
  "self": "你自己的名字",
  "people": { "张三": ["老三", "三哥"], "妈妈": ["母亲", "老妈"] },
  "role_words": ["老师", "同事", "朋友"]
}
```

`self` 是「这个库的主人」——关系层里自我陈述会归到这个名字下。
不写就退回 owner 名，再退回 `owner.title()`（会变成拼音，不好看，建议写）。

`role_words` 是可选的：提到 ≥4 次的角色词会自动建节点（没名字的人也有节点）。
文件请存成 UTF-8（带 BOM 也能读，代码按 `utf-8-sig` 解析）。

代码与数据分离：卸载插件不删数据。

---

## 常驻进程与环境变量（重要）

**所有进程都必须带 `PALACE_HOME`**，包括你自己写的定时脚本和常驻进程。
不设的话程序不会猜，也不会"顺手建个库"——它会直接报错：

```
FileNotFoundError: 数据库不存在，且没有设置 PALACE_HOME：…
  要么显式设置 PALACE_HOME 指向你的数据目录，要么跑 palace setup / palace init 建库。
```

这一条是流血换来的（2026-11-28）：常驻脚本忘了传这个变量，子进程落到默认目录、
建了个空库，消费端每 30 秒崩一次，看了一晚上日志才发现。

需要带环境变量的常驻件（装插件时 `plugin.js` 会自动传，自己写脚本时要自己传）：

| 进程 | 作用 | 少了会怎样 |
|---|---|---|
| `palace.mcp_server` | 给 agent 的检索工具 | agent 看不到记忆（工具起不来） |
| `palace.web` | 收采集数据的中转站 | 采集推不进来 |
| 你自己的 drain/定时脚本 | 把中转数据落成原料 | 数据堆在中转站，永不入库 |

`palace init` / `palace setup` 是例外：它们就是来建库的，允许在指定的 `PALACE_HOME` 下新建。

---

## 这一版不做什么

- **没有浏览器界面**：只给 agent 用（MCP + CLI）。要 UI 看 `sealed/README.md`。
- **单用户假设**：一个 `PALACE_HOME` 一个 owner；多用户的 prompt 与受控词表还没抽出来。
- **时区**：按本机时区算「今天」，跨时区会差一天。
- **关系（谁和谁是夫妻/发小）要自己写**：`person_links` 表在，但没有从对话自动推断关系的命令；
  人物图只回答「这件事跟谁有关」。
- **卡片去重是保守的**：`palace dedupe --cards` 只按标题判（同段 ≥0.90、跨段 7 天内 ≥0.85），
  不比正文。发现该并的没并，多半是标题改写过——调阈值前先看 `palace dedupe --cards` 的预览。

---

## 加工链路（每天跑什么）

```
原料 md（PALACE_HOME/data/raw/<owner>/pending）
  │  slice        切成情节（一段连续对话）
  ▼
情节 episodes
  │  cards        事件切分 → 三道闸 → 事件卡（要 LLM key）
  ▼
事件卡 cards(kind='event')      ← 检索的主战场，每张带 quote + 指回原文的 raw_ref
  │  derive       从情节提炼观察
  ▼
观察 observations ──facts──▶ 事实 facts ──relations──▶ 关系 relations
  │  embed（--with-cards）
  ▼
向量 embeddings（情节 / 观察 / 卡片）
  │  topics       按 data/topics.json 归纳主题卡（每张至少 2 张事件卡当证据）
  ▼
主题卡 cards(kind='topic')
  │  matters      主题内聚类 → 事项卡（第一次要手动跑一次）
  │  matters-daily 之后每天只做增量：认领新卡 + 重写有变化的现状
  ▼
事项卡 cards(kind='matter')
  │  people
  ▼
人物图 graph_edges(kind='about_person') / persons
```

每一步都是独立命令，可以单跑、可以预览（不带 `--apply` 只看不写）。
`palace daily` 把十步串成一条。

```

---

## 常用命令

```bash
python -m palace.cli status                  # 库状态
python -m palace.cli slice                   # 把新原料切成情节
python -m palace.cli cards --apply --limit 20   # 成卡（先不带 --apply 预览更省）
python -m palace.cli derive --apply --limit 50  # 提炼观察
python -m palace.cli facts --apply              # 观察收敛成事实
python -m palace.cli relations --apply --person 张三   # 关系：只看某个人
python -m palace.cli embed --with-cards         # 向量（顺手算卡片向量，事项要用）
python -m palace.cli topics --apply             # 主题卡（按 data/topics.json）
python -m palace.cli matters --apply            # 事项卡（第一次建，之后用 matters-daily）
python -m palace.cli matters-daily --apply       # 事项增量：认领新卡 + 改写现状
python -m palace.cli people --apply             # 人物图：人和卡片/观察连边
python -m palace.cli dedupe --cards --apply      # 卡片近重复折叠（记 dup_of，检索自动跳转）
python -m palace.cli redirects                  # 体检：去重后的卡能不能追到现行版
python -m palace.cli search --q "上次那个 bug"   # 检索
python -m palace.cli backup --full              # 备份
```

---

## 每日加工

一条命令跑完：

```bash
python -m palace.cli daily
```

等价于依次跑：切片 → 成卡 → 提炼观察（`--limit 200`）→ 事实 → 去重 → 关系 →
向量（含卡片）→ 主题卡 → 事项增量 → 人物图。每步单独报耗时和结果，日志写 `data/logs/daily.log`。

**第一次跑之前**要做两件一次性的事：

```bash
# 1) 写话题表（不然主题卡和事项卡是空的）
echo '{"装修": ["装修", "瓷砖"], "换车": ["换车", "二手车"]}' > "$PALACE_HOME/data/topics.json"
# 2) 建第一批事项（之后每天只跑增量，不重建）
python -m palace.cli matters --apply
```

有两条限制旗子，装完第一次跑很重要：

```bash
python -m palace.cli daily --card-limit 20   # 成卡最多处理 20 个情节（默认 120，防一次花太多）
python -m palace.cli daily --limit 50         # 提炼观察条数上限
```

成卡的进度记在 `PALACE_HOME/dist/`，跑过的情节不会重复花钱。
第一次全量成卡是按情节计费的，想先看效果就用 `cards --limit 5` 预览。

挂定时：

```bash
python -m palace.cli setup --schedule   # Windows: schtasks 每天 03:00；Unix: 打印 crontab 行
```

---

## 缺 key 会怎样

不会崩，但会**降级**：没有 embed key → 语义检索关掉，只剩关键词；
没有 llm key → 提炼观察/成卡跑不了。

`memory_status` 会明确告诉你当前状态：

```json
"capabilities": {
  "semantic": "disabled (no embed key: data/embed_key.txt)",
  "llm": "enabled",
  "rerank": true
}
```

## 备份与恢复

```bash
python -m palace.cli backup --full       # 备份（含原料）
python -m palace.cli backup --verify <名字>
python -m palace.cli backup --restore <名字> --passphrase <恢复口令>
```

口令丢了也能救：加 --local（前提是本机的 data/security.json 还在）。

```bash
python -m palace.cli backup --restore <名字> --local
```

它会在 stderr 明确写一行「本机恢复：跳过口令校验」，不会偷偷跳过。

---

## 隐私

- 默认不联网；只有 `derive`/`embed` 需要外部 API（你自己配 key）。
- 采集只推到 `127.0.0.1`，不出机器。
- 数据目录是你的全部对话原文，请自行加密磁盘与备份。

---

## 测试与发布

```bash
python -m pytest tests -q          # 13 个用例，CI 里跑 py3.10 / py3.12
python scripts/build.py            # 出三件产物：wheel + sdist + npm tgz（到 dist/）
```

CI（`.github/workflows/ci.yml`）做四件事：两个 Python 版本跑测试、空目录 `setup` 建库、
无 numpy 无 key 下 MCP 握手、打包并检查 wheel 里带没带迁移。
每个版本打 tag 并在 GitHub Release 附上 `dist/` 的三件产物。

---

## 技术档案

![记忆宫殿 · 技术档案](docs/tech-dossier.png)

原图：[docs/tech-dossier.png](docs/tech-dossier.png) · 可编辑源文件：[docs/tech-dossier.html](docs/tech-dossier.html)

## 许可

MIT。
