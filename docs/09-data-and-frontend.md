# 数据接入与可视化前端

> **本文目标：** 讲清两件「让它像产品」的事：如何让用户上传自己的数据文件（CSV/Excel/TSV/JSON）并立刻能分析，以及一个零构建前端如何把 SSE 进度、指标、图表、报告串起来；最后用 Chinook 真实库做一次离开内置数据的端到端验证。代码摘要用伪代码 + 注释。

---

## 一、数据接入：数据文件上传 → 建表 → 自动可见

演示库是内置的零售数据。但真实使用中，用户想分析自己的数据。`api/datasets.py` 把「上传一份数据文件」变成「数据库里多一张表」，而且**分析链下一次运行就能按 live schema 看到它**。

### 1.1 三步：解析 → 推断类型 → 建表

```python
# api/datasets.py -> ingest（伪代码）
def ingest(table, filename, raw_bytes):
    校验表名白名单 + 非内置表 + 体积上限
    按魔数优先、扩展名次要判定格式 → xlsx / xls / json / tsv / 文本
    文本按 BOM/UTF-8/GBK 解码并嗅探分隔符（, ; \t |）
    解析成 header + rows（单元格统一转字符串）
    清洗列名（去 BOM/控制字符，重名去重，保留中文）
    for 每一列:
        type = infer(values)        # 全整数→INTEGER；否则全数字→REAL；否则→TEXT
    创建表 + 批量 INSERT，列名一律用双引号标识符转义
    返回 {table, rows, columns:[{name,type}]}
```

> Excel（`.xlsx`/`.xls`）经 openpyxl / xlrd 解析，仅取首个 sheet；这两个库属于 API 层依赖，核心分析链路仍零依赖。

类型推断是「从宽到窄」试出来的：

```python
def infer(values):
    if 全部能 int():   return "INTEGER"
    if 全部能 float(): return "REAL"
    return "TEXT"
```

### 1.2 为什么「自动可见」

分析链拿 schema 靠的是运行时 `dataset_store.schema_summary(tenant_id)`（SQLite 下跑 `SELECT name FROM sqlite_master` 并按租户过滤）。所以只要表建进了 `analytics.db`，下一次 `loop.run` 读到的 schema 就自然包含新表，`list_schema` 工具也能列出来。

**但这只到「可见可查」为止。** 离线 mock 的规划器只认内置业务维度；要对任意新表用自然语言提问，需要配真实大模型，让它看着 schema 自由生成 SQL。这个边界必须说清楚（见 [限制](./10-limitations.md)）。

### 1.3 安全：三道防线

| 防线 | 做法 |
| --- | --- |
| 表名 | 严格白名单 `^[A-Za-z_]\w{0,62}$` |
| 内置表保护 | `customers/products/orders/order_items` 禁止覆盖 |
| 重复上传 | 版本化 `data__<tenant>__<table>__vN` + 逻辑 VIEW，不覆盖旧数据 |
| 标识符注入 | 列名用双引号转义（`"` 转 `""`），保留中文 |
| 规模 | 单文件 ≤ 5MB、行数 ≤ 200k |

`selftest_datasets` 用隔离的临时库验证：CSV/TSV/JSON/xlsx 建表类型正确、GBK 编码回退不乱码、列表可见、内置表被拒、非法表名（`x;drop table t`）、空数据、未知二进制与超 5MB 被拒；`storage.selftest_adapters` 另验重复上传版本递增与租户隔离。

---

## 二、可视化前端：零构建、单文件

`web/index.html` 是一个单文件页面，原生 JS + CSS，**不打包、不构建**，由 FastAPI 托管在 `/`。它走的是完整的异步链路：

```text
输入问题
  → POST /analyze/async          拿到 job_id
  → EventSource(/jobs/{id}/events)   实时进度：规划 / 各子 agent 起止 / HITL / 报告
  → GET /jobs/{id}               完成后取结果
  → 渲染指标卡 + 拉 /reports/{name} 的 SVG 图表与 markdown 报告
```

### 2.1 SSE 实时进度

前端用 `EventSource` 订阅 SSE。每收到一条事件，就往「进度日志」追加一行：`planned` 显示拆了几个子问题，`subagent_start/done` 显示哪个技能在跑，`report`/`done` 收尾。因为是**先落库再推、先回放再跟随**，即使页面打开得晚，也能看到之前的事件。

### 2.2 指标卡 + 图表 + 报告

- **指标卡**：从 `/jobs/{id}` 的结果里取总营收、订单数、客单价、token、成本等，做成卡片。
- **图表**：直接 `GET /reports/{svg}` 取 SVG（浏览器原生渲染 SVG），不需要图表库。
- **报告**：取 `/reports/{md}`，用一个**极简 markdown 渲染器**转成 HTML。

### 2.3 一处必须讲清的安全细节：先转义再套结构

前端要渲染报告里的 markdown。如果直接把文本当 HTML 插入，报告里任何 `<script>` 都会被执行。所以渲染器遵守一个顺序：

```javascript
// web/index.html（伪代码，关键顺序）
先 escape(text)            // 把 < > & 等转义成实体，脚本变成纯文本
再套结构                   // 在此基础上把 **粗体**、表格、标题转成 HTML 标签
```

**先转义、再套结构**，保证「内容永远只是内容」，不会变成可执行代码。这是一个很小但很关键的点。

### 2.4 鉴权与 SSE 的兼容

普通请求走 `Authorization: Bearer`；SSE 因为 `EventSource` 不能带 header，前端先调 `/jobs/{id}/ticket` 换**短时 ticket**，再用 `?ticket=` 订阅（拿不到 ticket 时回退 `?token=`，与 demo 的 `API_KEY` 兼容）。

### 2.5 历史侧栏

侧栏列出 `GET /jobs` 的历史任务，点击可回看某次运行的报告与图表。这是「运行历史」在界面上可见的部分。

---

## 三、真实数据案例：Chinook（外部库端到端 + 独立复核）

上传接口解决「用户带数据进来」，但一条更硬的问题还没回答：**离开内置零售库，整条流水线还灵吗？** Chinook 是公开的音乐商店 SQLite 库（11 张表、412 张发票、2021–2025），用来做这个「真实数据冒烟」：不改代码，只把数据指针指过去。

### 3.1 接入路径：改一个指针，链路自动换道

```python
# scripts/chinook_case.py（节选）
config.DATA = ROOT / "data" / "chinook" / "Chinook_Sqlite.sqlite"
res = loop.run(question, llm=LLM(), auto_approve=True)
```

- `semantics/context` 发现非内置库 → 语义块从 `metrics.json`（零售口径）切到 `auto:sqlite_values`（表行数 + 列值域，2632 字符）；
- 规划改走 `planner.plan_external`，产出单个 `free-query` 子问题（没有技能模板可套）；
- 探查走通用 ReAct（`list_schema` → `run_sql` → final），**没有断言与模板兜底**——正确性交给模型 + 外部复核。

### 3.2 三题与独立复核

案例不自我打分：每题另写一条**独立参考 SQL**，用 BIRD 评测器同款 `same_result`（行数一致、顺序无关、数值容差 1e-4）比对流水线结果。

| 题目 | 考察点 | 生成的 SQL 形态 | 复核 |
|---|---|---|---|
| 国家营收 Top10（去重客户数） | 单表聚合 + Top-N + COUNT(DISTINCT) | `GROUP BY BillingCountry … LIMIT 10` | ✅ 10/10 行一致 |
| 2024 年月度营收 | 真实日期格式识别（`'YYYY-MM-DD 00:00:00'`） | `strftime('%Y-%m', InvoiceDate)` | ✅ 12/12 行一致 |
| 品类销售额 Top10 | 三表 JOIN + 行项目金额口径 | `SUM(UnitPrice*Quantity)` JOIN `Track`/`Genre` | ✅ 10/10 行一致 |

结果：**3/3**，6 次 LLM 调用、$0.0018、端到端 7.5s（deepseek-chat，温度 0，2026-12-11）。工件：[eval/runs/chinook_case_20261211.md](../eval/runs/chinook_case_20261211.md)。

### 3.3 取舍与反例

- **为什么结果要外部复核**：free-query 路径没有任何结果不变量，模型写出「看起来对」的 SQL 就会直接进报告。参考 SQL 是外部裁判，不是流水线自证。
- **案例暴露并修掉的一个真问题**：free-query 的结论原先直接 `str(rows[0])`（字典原样进报告）；现在改为通用一行摘要（行数 + 首行键值），报告不再吐 Python 字面量。
- **边界**：外部库没有 `metrics`（总营收/订单数卡片为空），reporter 也只对三个内置技能绘图，所以 Chinook 报告是「结论 + 表格」形态。这是刻意的：宁可少画，不硬套零售口径。

复现：

```bash
mkdir -p data/chinook && curl -L -o data/chinook/Chinook_Sqlite.sqlite \
  https://cdn.jsdelivr.net/gh/lerocha/chinook-database@master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite
./.venv/Scripts/python.exe scripts/chinook_case.py --out eval/runs/chinook_case_20261211.md
```

注意：数据文件 ~1MB，不入库（`.gitignore` 已忽略 `/data/chinook/`）；需 API Key（free-query 离线直接降级为空结论，这是设计而不是失败）。

---

## 四、取舍与练习

### 4.1 为什么不用前端框架

一个「分析结果展示 + 实时进度」的页面，用原生 JS 完全够用。引入 React/Vue 会带来构建链、依赖管理、打包产物，与「开箱即跑、零构建」的目标相悖。**能力上限有限，但部署成本极低**——适合演示与内网工具。

### 4.2 反例

假设前端直接把报告 HTML 原样插入（不转义）。报告内容来自模型生成，一旦被诱导输出 `<img src=x onerror=...>`，就会在前端执行脚本。先转义再套结构，挡住的正是这类注入。

**练习一：跑数据接入自测。** `python -m api.selftest_datasets`，看它如何用临时库验证类型推断与注入拦截。

**练习二：观察 SSE。** 起服务后打开 `http://localhost:8000/`，提交一个问题，观察进度日志按 `planned → subagent_start/done → report → done` 逐步出现。

> **指标回指。** 前端展示的 token/成本来自 `/jobs/{id}` 的**每任务作用域计量**（`run_scope`）；数据接入的「可见可查」依赖 [架构](./02-architecture.md) 里运行时读取 live schema 的设计。

---

**本篇涉及的源码：** `api/datasets.py`、`api/selftest_datasets.py`、`web/index.html`、`api/selftest_web.py`、`scripts/chinook_case.py`（案例复现）。
