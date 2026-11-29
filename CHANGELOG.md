# 变更记录

## v0.1.13（2026-11-29）· README 改成产品页 + 插件说明重写

- `package.json` 的一句话简介改成中文开头（市场列表会截断，英文开头的前缀没信息量）。
- README 重排成产品页：**安装向导截图**（`media/wizard.png`，窗口内截取，不含桌面/个人信息）、
  30 秒上手表格、它解决什么（有/没有对比）、三个工具怎么问、一张脱敏的 recall 返回样例、
  三种装法、常见问题（联网/花销/隐私/数据在哪/本地模型）。
- 原文都保留在后面的「详细配置 / 数据放哪 / 加工链路」等章节，没有删内容。
- 标题里过期的 `v0.1.8` 修正。

### 新增整包 `memory-palace-0.1.13-bundle.zip`（约 550 KB）

解压 → 双击 `install.cmd` → 装好并弹向导。里面：`README.txt`（小白说明）、`install.cmd`、
`wheel/`（pip 包）、`plugin/`（DSH 插件包）、`sdist/`、`SHA256SUMS.txt`。

`install.cmd` 会先找 Python（找不到就打开下载页并说明勾选 Add to PATH）、装 wheel、再拉向导；
设 `MEMORY_PALACE_DRYRUN=1` 可以只打印步骤不装（CI/排错用）。

踩到的坑：pip 不认重命名后的 `palace_memory.whl`（"not a valid wheel filename"），
所以脚本改成按 `wheel\palace_memory-*.whl` 通配找文件，不再复制别名。

## v0.1.12（2026-11-29）· 装完插件自动弹向导（最后一块拼图）

问题：从 DSH 装上插件后，MCP 起来了，但**没人触发安装向导**——用户只会得到三个空工具，
不知道还要配 key。`quickstart` 再好看，没人点也白搭。

修法：`plugin.js` 在注册 MCP 之后做一次首启检查——

- 如果 `data/settings.json` 和 `data/llm_key.txt` 都不存在，且没有 `.wizard-opened` 标记，
  就用 `pythonw` 后台拉起 `palace quickstart --gui`（无控制台、不阻塞 DSH 启动）；
- 写一个 `.wizard-opened` 标记，**只弹一次**；想再弹就删掉这个标记；
- 设 `PALACE_NO_WIZARD=1` 可完全关掉这个行为；
- 非 Windows 平台不弹窗口，只在日志里提示跑 `palace quickstart`。

实测（stub 掉 DSH 的 ctx）：第一次 `apply()` 弹窗并写标记，第二次不再弹；`node --check` 通过。

## v0.1.11（2026-11-29）· 关掉黑窗口不再连图形窗口一起死

现象：从 cmd 里启动安装向导，关掉那个黑窗口，图形窗口也一起消失了。

原因：`python.exe` 是**控制台程序**——哪怕它弹的是图形窗口，底层仍挂着一个控制台。
从 cmd 启动时它继承了那个控制台，Windows 关闭控制台会向所有挂在上面的进程发关闭事件，
图形窗口也被连带结束。另外 `pythonw`（无控制台）下 `sys.stdout` / `sys.stderr` 是 `None`，
任何 `print` 都会抛 `AttributeError`，表现为“闪一下就没了”——这也是为什么第一版改成 pythonw 后压根不弹窗。

修法：

- 窗口版启动时，如果当前是 `python.exe`，自动改用 `pythonw.exe` + `DETACHED_PROCESS` 重启自己，
  **完全脱离控制台**；关哪个黑窗口都不影响。
- `cli.py` 在入口处兜住 `sys.stdout/stderr is None`（指向 devnull），无控制台运行不再炸。
- `config.py` 的那句“没设 PALACE_HOME”的警告也加了 None 保护。
- 定时任务改用独立任务名 + 带 `PALACE_HOME` 的启动脚本（v0.1.10 已做，这里一并记）。

验证：开一个 cmd 跑 `quickstart --gui`，GUI 进程是 `pythonw.exe`；杀掉 cmd 进程，
GUI 仍然活着（实测通过）。

顺带修掉一个打包泄漏：`npm pack` 会把 `palace/__pycache__/*.pyc` 一起带上（`files` 白名单管不到
目录内部），而 `.pyc` 里嵌着打包机的源码绝对路径。现在加了 `.npmignore`，`scripts/build.py`
每次构建前后都会清 `__pycache__`；三个产物里 pyc 数量实测为 0（tgz 从 455 KB 降到 164 KB）。

## v0.1.10（2026-11-29）· 真正的安装向导窗口

终端向导能用，但“其他安装包都是弹个窗口”这句话是对的——补上。

### 新增 `palace quickstart --gui`

用 Python 自带的 tkinter（**不用装任何东西**），弹出一个 780×700、居中的安装向导：

- 第 1 块：厂家下拉框（9 家预设）、Key 输入框（掩码显示）、「去哪拿 key」可点（自动开浏览器）、
  「测试连接」按钮（后台线程，不卡窗口，结果直接显示在下面一行）
- 第 2 块：向量方式下拉框（云端 / 本地 / 跳过），选云端才显示 Key，选本地会说明要先启动服务
- 第 3 块：目录输入 + 「浏览…」文件夹选择器
- 底部：「开始安装」+「注册每天 03:00 自动整理」勾选框 + 进度条 + 日志区（实时滚）
- 装完弹窗提示「重开一次 DSH 就能用」

### 重构

- 安装逻辑抽成 `quickstart.perform_install(...)`，终端版和窗口版共用同一份，不会两套行为。
- 窗口版在后台线程里装，界面不冻结；日志通过队列回到主线程刷新。
- 定时任务改用独立任务名 `PalaceMemoryDaily`，并且**先写一个带 `PALACE_HOME` 的启动脚本**再注册
  （原来直接把 python 命令塞进 schtasks，环境变量带不进去，到点会跑在默认目录甚至空库上）。

`pytest tests -q` → 13 passed；窗口启动实测截图正常，`quickstart --gui` 能拉到主界面。

## v0.1.9（2026-11-29）· 傻瓜式安装：三问之后全自动

之前装完还得：建目录、写 key 文件、抄三个口令、手写话题表、手写人物表、
**再单独装一个采集插件并起中转站**、挂定时、首次手动建事项。这些都不该让人干。

### 新增 `palace quickstart`

只问三样，其余全自动：

1. **精炼模型**：内置 9 家国内常用模型预设（DeepSeek / 百炼 / 智谱 / Kimi / 混元 / 千帆 /
   MiniMax / 阶跃 / 硅基流动），选编号 + 粘 key；向导会写出**去哪拿 key** 的网址，
   并**真的发一次请求验证**——401 说 key 不对、404 说模型名/地址不对、连不上说网络问题。
2. **向量**：云端服务，或者**本地/自建**（任何 OpenAI 兼容的 `/v1/embeddings`，Ollama、
   llama.cpp、vLLM 都行）。本地端点**不需要 key**；选"跳过"则退化成关键词检索。
3. **存放目录**：默认 `~/.dsh/palace`，回车即用。

自动完成：建目录、建库、跑完 11 个迁移、写 `data/settings.json`（模型地址/模型名）、
注册每日任务、打印库位置与状态。

### 新增 `palace inbox` + 采集直写

`cordis.patch.yml` 现在**同时挂载** `plugin.js`（MCP 工具）和 `collect/index.js`（采集）。
采集默认 `direct: true`：把每条对话追加到 `data/collector-outbox/*.jsonl`，
`palace daily` 第一步（`palace inbox`）按字节偏移幂等落成带哈希链的原料。

**同机使用不再需要中转站、不需要第二个常驻进程。** 多机共享一个库时才切回 relay。

### 运行时配置

`data/settings.json` 成为模型地址/模型名的来源，优先级：环境变量 > settings.json > 内置默认。
以后换模型不用改代码，只改这个文件（或重跑 quickstart）。

### 验证

- `quickstart --llm-provider deepseek --llm-key <假key> --embed skip --home <临时目录> --no-schedule --yes`
  → 建库成功、`settings.json` 正确、假 key 被如实判为不可用（不静默）
- `palace inbox`：2 条 jsonl → 1 个原料文件、`raw_files=1`；再跑一次 0 条（幂等）
- `pytest tests -q` → 13 passed

## v0.1.8（2026-11-29）· 干净环境验收：`pip install .` 现在真的能用

拿一台"空机器"（全新 venv、不装任何依赖）装了一遍，撞出两个真问题，都修了。

### 修掉

1. **`pip install .` 装完没有迁移文件**
   `pyproject` 声明 `palace = ["migrations/*.sql"]`，但 `migrations/` 在包根、不在 `palace/` 里，
   wheel 装出来是空的 → `palace setup` 直接失败（之前只是把静默失败改成了明确报错，没治本）。
   现在 `migrations/` 搬进 `palace/migrations/`，`config.py` 优先找包内、再退回包根（兼容旧布局）。
2. **没装 numpy 时 MCP 起不来**
   `mcp_server → relations → dedupe → import numpy` 这条链让 numpy 变成了事实上的硬依赖，
   而 README 承诺"不装也能跑，退化成关键词检索"。
   现在 `dedupe.py` / `obsvec.py` 的 numpy 改成可选：没有它只是向量聚类不可用，
   MCP 照常启动、关键词检索照常工作。

### 顺手清理

- `tools/`、`sealed/` 移出发布目录（放到 `releases/_not_in_package/`）：
  虽然 `.gitignore` 排除了，但整目录打 zip 时仍会带上真实人名和私人话题表。现在目录里没有了。
- `package.json` 的 `files` 去掉 `migrations`（已经在 `palace/` 里）。

### 干净环境验收（全新 venv，无 numpy / 无 key）

```
pip install .                     exit 0
site-packages/palace/migrations   11 个 .sql  ← 修前是 0
python -m palace.cli setup        exit 0，schema v11、26 张表
python -m palace.mcp_server       rc=0，stdout 3 行全 JSON，stderr 空
  serverInfo  palace 0.1.8
  tools       memory_recall / memory_status / memory_person
  status      ok，semantic disabled(no embed key)，rerank false
```

## v0.1.7（2026-11-29）· 卡片去重进包（重定向从此对别人也成立）

v0.1.6 加了合并重定向，但 `dup_of` 只有作者本机的 `tools/` 在写——**别人装完，重定向是空转的**。
这一版把卡片去重搬进包，补上这条腿。

### 新增 `palace dedupe --cards`

两轮，都很保守：

1. **同一段原料内**：标题相似 ≥0.90 就算同一件事（重建时一段常被切成 3-4 张近似卡）
2. **跨段但在 7 天内**：标题相似 ≥0.85 才算（同一天做的同一件事，措辞可能被改写）

只用标题判、**不比正文**：正文是按段生成的，同段不同事件的正文几乎一样，拿正文比会把不相干的事并掉。
留存规则：正文最长的那张（信息最全）。被折的写 `status='superseded'`、`valid_to=now`、`dup_of=留存卡`，
并记一条 `audit_log`。`palace daily` 的「去重」步骤已带上 `--cards`。

### 验证

- **合成用例**：6 张卡、两组近重复（1 组同段 + 1 组跨段）+ 2 张独立 → 折 2 张、独立的一张没动、
  `dup_of` 正确、`palace redirects` 显示 `走到现行卡 2 / 其余全 0`
- **生产库副本**（1790 张现行卡）：`0 组近重复`——作者本机已被 `tools/` 的四轮去重跑到收敛，
  新实现没有多折一张（说明它不会乱并）

### 顺带修的

`ref_key()` 现在兼容 `raw_ref` 写成单个对象（`{...}`）而不是数组（`[{...}]`）的旧数据——
之前遇到这种会 `KeyError: 0` 直接崩。

## v0.1.6（2026-11-29）· 合并重定向：被折掉的卡能追到继承人

去重不删卡，只把被并掉的标 `superseded` 并记 `dup_of=留存卡`。但检索按 id 取卡时
（FTS 候选、语义候选、沿 `card_links` 扩散）可能取到那张已经被折掉的——它已经不是现在的说法了。

### 新增

- **`palace/redirects.py`**：沿 `dup_of` 解析到现行卡。
  - 最多 10 跳（本库实测最长 8 跳：1 跳 1603 条、2 跳 560、…、8 跳 2 条）
  - 防环、防悬空
  - 链尽头分成三种：**现行** / **已退役（archived，合理）** / **旧版没指针（该归置）**
- **`palace redirects`** 体检命令：一次看清重定向多少条、链多深、多少走到现行卡、多少已退役。
- `search_v3.py` 三处按 id 取卡（FTS / 语义 / 扩散）改走解析；扩散时若继承人已在结果里就跳过，不产生重复。

### 本机数据归置（一次性，`tools/fix_orphans.py`，undo 清单在 `data/orphan-fix-undo-*.json`）

之前有 **1075 张**卡处在“被取代但没接后继、也没写失效时间”的中间态（主要是 8 月那批，
11-23/11-26 两次重建整批作废时没记指向）。按 A+B 处理：

- **A 内容级回填**：时间窗 ±3 天 + 余弦 ≥0.90 + （标题相似 ≥0.5 或原话互含）+ 最佳/次佳差 ≥0.03
  → **144 张接上现行卡**
- **B 明确退役**：接不上的 **931 张**标 `archived`；**不编 `valid_to`**（当年没记，硬填就是造假）
- 归置后体检：`走到现行卡 449 / 尽头已退役 1910 / 悬空 0 / 环 0 / 链太长 0 / 旧版没指针 0`

### 已知缺口（诚实记一笔）

包里的 **`palace/dedupe.py` 目前不处理卡片**（只处理观察和事实），写 `dup_of` 的三个脚本都在
作者的 `tools/` 里。所以**新装用户的 `dup_of` 永远是空的**，这套重定向对他们等于不生效。
等卡片去重搬进包，这条才对我们以外的人也成立。

## v0.1.5（2026-11-29）· 不再"静默建空库"，环境变量只有一个来源

起因：2026-11-28 晚上本机出过一次事故——常驻脚本没把 `PALACE_HOME` 传给子进程，
子进程按默认值落到了 `~/.palace`，`db.connect()` 顺手建了一个 4 KB 的空库，
此后每次 drain 都在空库里找 `relay_inbox`，每 30 秒崩一次，一晚上没人发现
（日志还把 traceback 末行截掉了）。

### 代码

- **没设 `PALACE_HOME` 时，写路径不再新建库**：`db.connect(create=False)` 会直接抛
  `FileNotFoundError` 并告诉你怎么做。只有 `init` / `setup` 显式传 `create=True` 才建库。
  这样"路径配错了"会立刻报错，而不是伪装成"表不存在"。
- **`config.HOME_EXPLICIT`**：有没有显式指定数据目录，别的模块可以据此决定能不能建库。
  没有指定时，导入 config 会往 stderr 打一行警告。
- **drain 遇到"库存在但没有 `relay_inbox` 表"直接跳过并说明**，不再每 30 秒崩。
- 发布包与生产代码同步。

### 本机运维修复（不进包）

- 作者本机的 **55 个脚本**各自抄的 `PALACE_HOME` 默认值全部删掉，
  统一走 `palace.config.HOME`。两份默认值不一致正是这次连错库的放大器。
- `tools/drain_loop.py` / `tools/watchdog.py`：把 `PALACE_HOME` 写回自己的环境，子进程才能继承。
- `tools/drain_loop.py` 日志改存**尾部** 800 字（原来存头部 500 字，正好切掉异常末行）。
- `tools/watchdog.py` 的 `audit()`：库不存在就跳过写审计，不再顺手建空库。

验证：没设 `PALACE_HOME` 执行 `db.connect()` → 明确报错、`~/.palace` 没有被创建；
显式 `PALACE_HOME` 下 `palace init` → schema v11、26 张表、完整性 ok；drain 正常入库、剩余 0。

## v0.1.4（2026-11-27）· 主题卡取数改走图 + 自称不再写成拼音

- **主题卡取数改成走 `about_topic` 边**。原来按关键词扫事件卡，泛词（`L1`/`L2`/`卡片层`）会把
  健康、买车、家庭这些无关卡也扫进来，脉络直接写飞——真库上实测到的问题。
  现在优先用图里的边（向量建的、已归一到同一个话题），没有边才退关键词，
  且**必须命中话题名本身**，否则不算。
- **`"self"` 字段**：`data/people.json` 可以写 `"self": "你自己的名字"`。
  原来 `relations.py` 用 `owner.title()` 兜底，库里就写出了英文的 owner 名，
  和 persons 表里的中文名对不上，关系层按人聚合时劈成两半。
- `relations.py` / `people.py`：新增 `people.self_name()`，关系层统一走它。

### 本机数据修复（一次性脚本，改动前已备份库文件）

- 41 张陈旧主题卡上的边迁到 current card（迁 1123 条、合并重复 1434 条），旧卡标 `archived`。
  话题覆盖因此变全：最大的三个话题分别从 1168/804/955 张涨到 1320/970/1075 张。
- 关系层里 11 条用拼音写自己的记录归一成中文名；`person_links` 17 条去重到 10 条（同一对人只留最具体那条）；
  关系卡从 5 张补到 13 张（补齐缺失的人，并重建被污染的那张）。

## v0.1.3（2026-11-27）· 时间查询排序

- **「本周都做了啥」这类问句，第一名不再是三个月前的旧卡**。上一版只做到"时间路命中的卡不会被相关性下限筛掉"，
  但排序仍按综合分，结果区间内的卡拿 0.68 分、被「做/啥」这种高频词命中的九月旧卡（6.48 分）压住。
  现在有 `time_filter` 时：**区间内的卡先出**，区间内仍按分数排、同分按时间倒序。
  实测「本周都做了啥」→ 11-24 / 11-25 的卡排头；「上周我媳妇说到什么」→ 全落在 11-16..11-22 区间内。

## v0.1.2（2026-11-27）· 主题卡 / 事项卡进包 + 发布前清理

### 补上（最后一层，链路闭合）

- **主题卡 `palace topics`**：按 `data/topics.json` 归纳话题脉络。话题是**用户自己的**，
  代码里不写死任何话题（原来那份写死了十个私人话题的 `TOPICS` 字典没有进包）。
  每张主题卡至少挂 2 张事件卡当证据（D23），同时写 `about_topic` 边——事项层靠它分组。
- **事项卡 `palace matters`**：主题内按向量聚类 → LLM 起名并写「现状/最近变化/未决」。
  同名事项先判重叠：重叠够多合并，不重叠改名区分，不默默覆盖。
- **事项增量 `palace matters-daily`**：新卡按余弦认领到最近的事项，某事项新增 ≥2 张才重写现状。
  每天一个小钱，比全量重建便宜。
- **卡片向量 `palace embed --with-cards`**：原来 `embed` 只补情节和观察，卡片没有向量，
  事项聚类无从下手（这条也是缺的）。
- `daily` 扩到十步：切片 → 成卡 → 观察 → 事实 → 去重 → 关系 → 向量（含卡片）→ 主题卡 → 事项增量 → 人物图。

### 发布前清理（安全 / 可移植）

- **采集插件不再写死作者机器**：`collect/index.js` 的 machine/token/outbox/projcache 四个路径
  全部从 `PALACE_HOME` / `DSH_HOME` 派生；`ownerByCwd` 默认为空、`defaultOwner` 为 `default`
  （原来写死了具体的 owner 名与目录名）。
- **新增 `.gitignore`**：`data/`、`*.db*`、`*_key.txt`、`relay_token.txt`、`security.json`、
  `first-run.txt`、`__pycache__/`、`*.bak-*`、`tools/`、`sealed/`、`REPORT.md` 全部排除。
- **`config.py` 不再用作者盘符兜底**：`PALACE_HOME` 没设时落 `~/.palace`；
  想沿用旧目录自己设 `PALACE_LEGACY_HOME`。
- **中转站默认监听改 `127.0.0.1`**（原 `0.0.0.0`），与文档一致；要外网自己写 `data/web_host.txt`。
- **重排（rerank）默认关**：`PALACE_RERANK=1` 才开；`memory_status` 的 `rerank`
  现在联动 `llm.has_key()`，没 key 就报 `false`（原来会对用户谎报 true）。
- **迁移目录缺失不再静默**：空库找不到 `migrations/` 直接报错并说明怎么装（原来会"迁移：无"然后跑空）。
- 删掉 5 个 `*.bak-*`、死模块 `palace/slice2.py`、`__pycache__`（`palace/__pycache__` 里 40 个 pyc
  每个都内嵌作者绝对路径，`files` 会把它们打进 npm 包）。

### 验证

全新 `PALACE_HOME`：`init`（v11）→ 两段对话 `append`/`slice` → `cards --apply`（2 情节 → 4 张卡）
→ `embed --with-cards`（4 张卡片向量）→ `topics --apply`（2 张主题卡 + 4 条证据边）
→ `matters --apply`（1 张事项卡，覆盖 2 张事件卡）→ `matters-daily --apply`（认领 2 张、重写现状）
→ `people --apply`（3 条 about_person 边）→ `daily` 十步全绿。
无 key 时 `cards`/`topics`/`matters` 都明确报错退出（rc=2），不静默产出空结果。

## v0.1.1（2026-11-27）· 补上成卡与人物图

这一版只补功能，不改已有行为。

### 补上（原来缺了就跑不完）

- **成卡进包**：新增 `palace cards`。此前 `cards(kind='event')` 没有任何生成入口——
  装完每天跑 `daily` 也永远没有卡片，而卡片正是"带出处的事件卡"这个卖点本身。
  原 `tools/rebuild_v4.py` 迁成 `palace/cards.py`，依赖新增的
  `palace/eventcut.py`（事件切分）与 `palace/eventfilter.py`（三道闸），
  不再依赖作者本机脚本、不再写死盘符路径；进度按 owner 分文件，跑过的情节不重复花钱。
- **`daily` 加入成卡与人物图**：切片 → 成卡 → 观察 → 事实 → 去重 → 关系 → 人物图 → 向量。
  新增 `--card-limit`（默认 120），防止首次全量成卡一次烧太多。
- **人物图进包**：新增 `palace people`（原 `tools/build_person_graph.py`）。
  别名表走 `data/people.json`，没有文件时只按角色词建节点，代码里不含任何名字。
  连边有精度过滤：只在标题/原话命中，或正文出现 ≥3 次时才连。
- **迁移 0011**：`graph_edges` / `concepts` / `persons` / `person_links` 四张表原来只存在于
  作者本机的库（由 `tools/` 下手建），**全新安装缺这四张表**，人物图与事项维护直接
  `no such table`。现在由迁移创建，`IF NOT EXISTS`，对已有库幂等。

### 修掉

- `people.json` 带 BOM 时静默读不到（Windows 记事本 / PowerShell 写出来默认带 BOM）：
  `people.py` 与 `persongraph.py` 改按 `utf-8-sig` 读。
- `config.SCHEMA_VERSION` 写死 2、实际库到 10/11：改注释说明"仅展示，真实版本看
  `schema_version` 表"，常量对齐。
- README 三处：`search "..."` 少了 `--q`；`recall --person` 其实在 `relations` 下；
  「本机恢复」那段代码块写成 `` `ash ``。

### 验证

全新 `PALACE_HOME` 从零跑通：`setup`（到 schema v11）→ `append` 十轮对话 → `slice` →
`cards --apply`（1 情节 → 1 卡，`quote` / `raw_ref` / 置信齐全）→ `daily` 八步全绿 →
`people --apply`（3 条 `about_person` 边）→ `search --q` 能召回该卡。
无 LLM key 时 `cards` 明确报错退出（rc=2），不静默产出 0 张卡。

## v0.1（2026-11-27）· 首个可发布候选

这一版的目标不是加功能，而是**让它能被别人装上、并且不会骗人**。
下面每一条都对应审查里确认过的问题。

### 修好的（阻断上架类）

- **首连不再被污染**：数据库迁移的进度输出从 `stdout` 改到 `stderr`。
  之前全新装好后第一次连接，`stdout` 前面会先冒出「迁移 0001_init.sql -> v1」，
  MCP 客户端解析 JSON-RPC 直接失败。
- **`memory_person` 不再 NameError**：补上了调用处缺失的 `_first_person()`（用 `people.person_names()`）。
- **备份现在真的能恢复**：清单里记的是相对路径（`raw/<owner>/pending/x.md`），
  校验与恢复都按相对路径找；旧清单（只记文件名）保留兼容。
- **库丢了也能恢复**：`restore` 原来自带"先做救援快照"，但库文件不存在时这步会抛错，
  导致最需要恢复的场景反而恢复不了。现在库不存在就跳过救援快照，直接恢复。
- **同一秒两次备份不再撞名**：快照目录名冲突时自动加序号。
- **删掉个人路径与身份残留**：
  - `llm.py` / `embed.py` 不再回退去读旧部署目录里的 key 文件
  - `mcp_server.py` 里写死的两个 AI 名字移除
  - `config.py` 的旧部署目录兜底保留，但只在 `PALACE_HOME` 未设置时生效（见"还没做的"）

### 修好的（行为类）

- **纯时间查询不再被误杀**：相关性下限会过滤"没有关键词也没有语义分"的结果，
  而时间路命中的卡正好是这种——「本周都做了啥」之前返回 0 条。现在时间路命中直接放行。
- **读路径不再写库**：检索时更新 `hits` / `strength` 的行为改为默认关闭
  （`PALACE_TOUCH_HITS=1` 才写）。检索不该改数据，多实例下也避免写锁竞争。
- **原料追加失败不再截断**：写库失败时原来会把文件截断回旧偏移，
  会连带删掉别的进程刚写入的条目、直接断哈希链。现在只报错、不截断。

### 测试

- **补 `tests/conftest.py`**：13 个 pytest 用例原来全报 `fixture 'tmp' not found`，
  现在 `pytest tests` → **13 passed**。
- 三个独立测试脚本的路径隔离补齐（`RAW_PENDING` / `RAW_REFINED`），
  它们之前会把原料写到真实目录去；现在各用一个临时 home，互不干扰。
- `test_backup`、`test_bugfixes` 的断言对齐到当前实现（`counts.raw_files`、递归找原料）。

### 打包

- **包根补 `package.json` + `cordis.patch.yml` + `plugin.js`**：
  原来清单在 `plugin/dsh-palace/` 里，市场"添加插件"指向包根会直接失败。
- **路径不再写死**：`plugin.js` 用 `import.meta.url` 算出包目录，
  `PALACE_HOME` 默认 `$DSH_HOME/palace`，用 `python -m palace.mcp_server` 启动（不是脚本模式）。
- **`failOnStartupError: true`**：起不来要让用户看见，不再静默"装了没工具"。
- **补 `pyproject.toml` / `requirements.txt`**：真依赖只有 `numpy`、`jieba`，都属可选。
- **重打内容**：迁移补到 `0010_cards_quote.sql`；采集插件用生产版（14 KB，含 `AbortSignal.timeout` 修复）。

### 还没做的（见 REPORT.md）

- 恢复口令丢失后无法恢复
- WebUI 默认 `0.0.0.0`
- 重排默认开启（每次检索多一次 LLM 调用）
- 全局缓存用"条数"做 key，等量替换不刷新
- 多用户假设、时区硬编码

### 定位调整：agent-only

- **封存浏览器界面**：palace/web.py 的 UI 路由、palace/static/、locale/、docs/、icon.svg、
  以及 	ools/build_mindmap*.py 全部移到 sealed/（不删，见 sealed/README.md）。
- **中转站保留但只做数据入口**：palace web 现在默认 relay-only——
  只放行 /api/relay/push、/api/relay/status、/api/health，其余一律 404。
  想恢复完整 UI：PALACE_WEB_UI=1 并把 sealed/palace/static 移回来。
- cli web 子命令改为提示「本版已封存浏览器界面」。
- package.json 去掉 exports（locale/icon），iles 只保留 agent 需要的东西。

### 补上"陌生人能用"的三件

- **`palace setup`**：一条命令建库 + 生口令 + 查 key + 打印下一步；`--schedule` 顺便注册每日任务。
- **`palace daily`**：切片 → 提炼 → 事实 → 去重 → 关系 → 向量，六步串成一条，
  每步报耗时与结果，日志 `data/logs/daily.log`，失败步骤单独列出。
- **缺 key 的显式提示**：`llm.py` / `embed.py` 加 `has_key()`；
  `memory_status` 返回 `capabilities`（semantic / llm / rerank），不再"悄悄降级"。

### 本机免口令恢复

- security.local_restore_ok() + backup.restore_snapshot(..., allow_local=True) +
  palace backup --restore <名字> --local。
- 口令丢失不再等于备份作废：只要 data/security.json 还在本机，就能显式走本机恢复；
  stderr 会写明走了哪条路。
