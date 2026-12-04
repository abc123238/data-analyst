# 企业数据分析 Multi-Agent（自动数据分析师 / BI Copilot）

自然语言问一句 → 规划子问题 → 子 agent 并行探查（上下文隔离）→ 沙箱执行取数/绘图 → HITL 确认 → 产出带图表的分析报告。**核心链路零外部依赖（仅 Python 标准库），开箱即跑。**

## 快速开始

```bash
# 1) 直接跑（会自动用标准库生成本地演示库，不联网下载任何数据）
python main.py "近两年营收趋势和各品类占比怎么样" --yes

# 2) 跑统一评测（金标准回归 + 自纠错消融 + 报告质量评审）
python -m eval.run_eval

# 3) 单独看自纠错消融基准（单步 vs 读错重试）
python -m eval.repair_bench

# 4) 自纠错单例自测（故意发错 SQL → 读错误 → 修正重试 → 成功）
python -m agents.selftest_repair

# 5) 容错自测（策略崩溃/工具报错/未知工具/LLM 失败降级）
python -m agents.selftest_fault

# 6) 指标管线自测（模拟 LLM 调用，验证 token/成本/延迟聚合）
python -m telemetry.selftest
```

产出在 `reports/`：一份 `.md` 报告 + 若干 `.svg` 图表。

启动 HTTP 服务（需 `pip install -r requirements-api.txt`；本机已装 FastAPI 可直接跑）：

```powershell
uvicorn api.app:app --host 0.0.0.0 --port 8000
python -m api.selftest_api      # 或用 TestClient 直接自测整条 HTTP 链路
# 浏览器打开 http://localhost:8000/ 即可视化 demo（提问→实时进度→图表→报告）
```

接入真实大模型（可选，OpenAI 协议网关，DeepSeek/Qwen/OpenAI 通用）：设置环境变量后自动切换在线模式，失败自动回退离线 mock：

```powershell
$env:LLM_BASE_URL="https://api.deepseek.com/v1"
$env:LLM_API_KEY="sk-..."
$env:LLM_MODEL="deepseek-chat"
python main.py "各区域销售额分布" --yes
```

## 目录分层（对标 strix 的 harness 分层）

```
main.py              CLI 入口
config.py            路径与运行时配置
data/seed.py         标准库生成演示库（零售订单数据，固定种子可复现）
runtime/loop.py      运行时主循环：规划→探查→HITL→汇总，每步打 OTel span
agents/
  react.py           通用 tool-calling 循环 + LLMPolicy/ScriptedPolicy（策略可替换）
  toolkit.py         工具注册表：run_sql / run_python / list_schema
  planner.py         规划智能体：LLM 出计划，回退关键词规划
  explorer.py        探查子 agent：每子问题跑独立工具循环，上下文隔离
  reporter.py        汇总智能体：聚合摘要 + 沙箱绘图 + 出报告
  selftest_repair.py 自纠错自测：错误 SQL → 观察回灌 → 修正成功
  selftest_fault.py  容错自测：策略崩溃/工具报错/未知工具/LLM 降级
skills/              SKILL.md 渐进加载（规划只看索引，用到才读正文）
  loader.py
  revenue-trend/SKILL.md
  category-breakdown/SKILL.md
tools/
  db.py              只读 SQL + 风险分级（危险语句拒绝）
  pyexec.py          沙箱执行 Python
  mcp_servers.py     把工具暴露为标准 MCP server（可选，pip install mcp）
sandbox/
  executor.py        可插拔沙箱：process(零依赖) / docker(容器真隔离) / e2b(远程)，不可用自动降级 process
  selftest_backend.py 沙箱后端自测：process 执行 + 后端选择/自动降级
telemetry/
  otel.py            轨迹(JSONL)+指标(counters/histograms)采集；装了 OTel 且配 OTLP 则实时导出
  selftest.py        指标管线自测（token/成本/延迟）
  traces/            span 轨迹 JSONL（含 parent_id 父子链、耗时、状态）
  metrics.json       指标汇总（token/成本/延迟直方图/工具调用/成功率）
hitl/gate.py         人在回路闸门：危险/发布动作前人工确认
llm/client.py        标准库 urllib 实现，兼容 OpenAI 协议网关
eval/
  run_eval.py        统一评测：① 金标准回归 ② 自纠错消融 ③ 报告质量评审
  repair_bench.py    自纠错消融基准：故障注入，单步 vs 读错重试
  judge.py           LLM-as-judge 报告评分（离线规则兜底）
  golden.json        金标准问题集
api/
  app.py             FastAPI 服务：/health /analyze /analyze/async /jobs /reports（可选 Bearer 鉴权，防路径穿越）
  service.py         纯逻辑封装（无 FastAPI 依赖），TestClient 可直测
  jobs.py            异步任务：SQLite(WAL) 存 jobs+job_events；inline 线程池 / queue 可领取队列；事件先落库再置终态
  selftest_api.py    HTTP 同步链路自测
  selftest_jobs.py   异步任务全链路自测（提交→轮询→SSE→历史）
  selftest_web.py    Web 页面托管 + 报告/图表可访问自测
  datasets.py        数据接入(CSV/TSV/JSON/Excel)：解析→类型推断→建表，列名安全引用，保护内置核心表
  selftest_datasets.py 数据接入自测（类型推断/列表/保护表/注入拦截）
workers/
  runner.py          独立任务消费进程：原子领取 queued 任务执行，启动/周期回收卡死任务（多进程横向扩展）
  selftest_queue.py  队列模式自测：原子领取 / 崩溃回收 / worker 端到端 / queue 模式
web/index.html       最小可视化前端（原生 JS + SSE，零构建）：实时进度 + 指标卡 + 图表 + 报告渲染 + 历史
Dockerfile           生产镜像（非 root 用户 + HEALTHCHECK，uvicorn 启动）
docker-compose.yml   api + 可选 jaeger 一键起
requirements-api.txt / requirements-optional.txt  可选依赖（FastAPI / MCP、OTel、E2B）
.github/workflows/ci.yml   CI：自测 + 评测回归 + 镜像构建
```

## 2026-Q4 热点能力落点

| 热点能力 | 本项目的落点 |
|---|---|
| agent loop | `agents/react.py`：ReAct tool-calling 循环，策略与工具执行解耦；在线 LLM 决策、离线 Scripted 策略跑同一套循环，带最大步数与终止条件 |
| SQL 自纠错 | 工具报错作为 observation 回灌，模型改写 SQL 重试；`selftest_repair` 可复现「错误→修正→成功」 |
| 全链路容错 | LLM 超时+指数退避重试；策略崩溃→降级结束；工具/未知工具报错→观察回灌不崩；**LLM 失败自动回退模板策略**；单子问题失败隔离不拖垮整体 |
| subagent 上下文隔离 | `agents/explorer.py`：每个子 agent 跑自己的工具循环，只拿自己的子问题+schema+技能正文，原始大结果不回流主上下文，只返回摘要（`react._shrink` 对回灌观察截断） |
| SKILL.md 渐进加载 | `skills/loader.py`：规划阶段只读 name/description，实际用到才 `load()` 全文 |
| MCP 工具层 | `tools/mcp_servers.py`：db / py 两个 FastMCP server（只读 SQL、沙箱执行） |
| sandbox | `sandbox/executor.py`：可插拔后端 process/docker/e2b；docker 容器 `--network=none --memory --cpus --read-only` 真隔离，不可用自动降级 process；环境变量白名单（不泄漏 Key）、超时、SQL 只读连接+限行 |
| eval flywheel | `eval/run_eval.py`：① 金标准回归（结果对齐直连真值）② 自纠错消融（单步 6.2% → 自纠错 93.8%，+87.5pt，平均 2.1 步修复）③ LLM-as-judge 报告评分（离线规则兜底，5/5） |
| OTel tracing | `telemetry/otel.py`：pipeline/planner/explorer/reporter/tool/llm 全链路 span（父子链、耗时、状态）落 JSONL；配 `OTEL_EXPORTER_OTLP_ENDPOINT` 即实时发往 Jaeger |
| Metrics | token / 成本 / 延迟直方图 / 工具调用成功率 → `metrics.json`；`record_llm` 从 API usage 采集 |
| HITL | `hitl/gate.py` + `runtime/loop.py`：报告发布前过闸，`--yes` 或非交互按安全策略自动放行 |
| 异步任务/流式 | `api/jobs.py`：提交即返 job_id，进度事件落 SQLite(WAL)；`/jobs/{id}/events` 用 SSE 回放+跟随，`/jobs` 持久化运行历史；`TASK_MODE=queue` 时 SQLite 即队列，`workers/runner.py` 原子领取执行，可多进程横向扩展 + 心跳超时回收卡死任务 |
| 可视化前端 | `web/index.html`：原生 JS + `EventSource`(SSE) 实时进度，指标卡 + SVG 图表 + 极简 markdown 渲染，走 `/analyze/async → /jobs/{id}/events → /jobs/{id}` 完整异步链路；零构建、随服务托管于 `/` |
| 数据接入 | `api/datasets.py`：CSV/TSV/TXT/JSON/Excel(xlsx·xls) 上传→按魔数分流解析、编码/分隔符自适应→类型推断(INTEGER/REAL/TEXT)→建表；表名白名单 + 列名双引号转义防注入 + 保护内置核心表；分析链按 live schema 自动可见 |
| 性能/成本门禁 | `eval/gate.py`：固定负载按阈值断言 工具成功率 / 单次耗时 p95 / LLM 延迟 p95 / 总成本，超标非零退出进 CI；离线无真实 LLM 时延迟与成本如实 SKIP |

## 可观测（轨迹 + 指标）

每次运行会产出：
- `telemetry/traces/spans_*.jsonl`：每个 span 一行，含 `trace_id/span_id/parent_id/duration_ms/status`，可还原调用树。
- `telemetry/metrics.json`：`llm_tokens_total`、`llm_cost_usd_total`、`llm_latency_ms`（含 p50/p95）、`tool_calls_total`、`pipeline_runs_total`、`span_duration_ms` 等。

想看 Jaeger 可视化（需本机已装 Docker，项目不自动下载）：

```bash
docker run -d --name jaeger -p 16686:16686 -p 4317:4317 jaegertracing/all-in-one:latest
```

```powershell
$env:OTEL_EXPORTER_OTLP_ENDPOINT="http://localhost:4317"
pip install -r requirements-optional.txt   # opentelemetry exporter
python main.py "近两年营收趋势" --yes
# 打开 http://localhost:16686 查看整条 trace
```

未装 Docker / 未装 opentelemetry 时，照样有 JSONL 轨迹与 metrics.json，不影响可复现性。成本按 `LLM_PRICE_IN_PER_1K` / `LLM_PRICE_OUT_PER_1K` 估算。

## 安全边界

- SQL 工具强制只读连接，`classify()` 拦截 INSERT/UPDATE/DELETE/DROP 等写操作。
- 沙箱只放行 `PATH/SystemRoot/TEMP/PYTHONIOENCODING`，不把 API Key 等敏感变量带进被执行代码。
- 若把沙箱升级为生产级，应替换为容器 / gVisor / Firecracker / E2B，并在 MCP server 前置鉴权。

## 生产化（服务化 + 容器 + CI）

**沙箱可插拔**（`SANDBOX_BACKEND` 切换，不可用自动降级 `process`）：

| 后端 | 隔离级别 | 依赖 |
|---|---|---|
| `process`（默认） | 进程级：临时目录 + 环境变量白名单 + 超时硬杀 | 无 |
| `docker` | 容器级：`--network=none --memory 256m --cpus 1 --read-only --tmpfs` | 本机 Docker |
| `e2b` | 远程 VM 级 | `E2B_API_KEY` + e2b SDK |

**HTTP 服务**（`api/app.py`）：

- `GET /health` → 状态 + 当前沙箱后端信息
- `POST /analyze` `{"question": "...", "auto_approve": true}` → 同步返回报告 + 图表 + 指标；设 `API_KEY` 后需 `Authorization: Bearer <key>`
- `GET /reports/{name}` → 取报告/图表（做了路径穿越校验）
- 纯逻辑在 `api/service.py`，不依赖 FastAPI，`api/selftest_api.py` 用 TestClient 跑整条链路

**异步任务 + 流式进度 + 运行历史**（`api/jobs.py`）——同步阻塞接口的生产化替代：

- `POST /analyze/async` → **202** + `{job_id, status:"queued"}`，不阻塞请求
- `GET /jobs/{id}` → 任务状态（queued/running/succeeded/failed）+ 结果摘要 + 事件数
- `GET /jobs/{id}/events` → **SSE**（`text/event-stream`）流式进度：先回放已产生事件，再跟随到终态（planned / subagent_start/done / hitl / report / done）
- `GET /jobs` → 历史运行列表（SQLite 持久化，重启可回看）
- 设计要点：进度事件先落库再置终态（SSE 不漏尾事件）；token/成本用计数器快照**差分**按任务计量，避免进程累计值串数

**执行模式**（`TASK_MODE`，零外部依赖）：

| 模式 | 怎么跑 | 适用 |
|---|---|---|
| `inline`（默认） | API 进程内线程池执行 | 演示、单机 |
| `queue` | API 只入队；`python -m workers.runner` 独立进程消费（可多开横向扩展） | 多 worker 部署 |

queue 模式把 SQLite 当任务队列：`BEGIN IMMEDIATE` 原子领取（多 worker 不会抢同一条）；每个进度事件顺带刷新心跳；worker 启动及每 30s 调 `requeue_stale`，把心跳超时（默认 120s）的 running 任务**回收重跑**，所以单个 worker 崩溃不会让任务永久卡死。

```powershell
$env:TASK_MODE="queue"
uvicorn api.app:app --host 0.0.0.0 --port 8000      # 只负责入队/查询/SSE
python -m workers.runner                            # 另起（可多开）执行任务
python -m workers.selftest_queue                    # 队列模式 + 崩溃回收自测
```

**容器与 CI**：

```bash
docker build -t data-analyst-agent .
docker compose up            # api 在 :8000，附可选 jaeger
```

`Dockerfile` 非 root 用户运行 + `HEALTHCHECK` 探活；`.github/workflows/ci.yml` 跑全部自测 + 评测回归 + 镜像构建。

## 数据接入（上传自己的数据文件）

不局限于演示库——可把 **CSV / TSV / TXT / JSON / Excel(xlsx·xls)** 建成表，自动识别编码（UTF-8/GBK/UTF-16）与分隔符，分析链下一次运行即按 live schema 自动看到新表。

- `POST /datasets`（`multipart/form-data`：字段 `table` + 文件 `file`）→ 按魔数/扩展名解析、类型推断后建表，返回行数与列类型
- `GET /datasets` → 列出所有表（含内置演示表，标注 `protected`）+ 行数 + 列
- 安全：表名严格白名单（`[A-Za-z_]\w*`）；列名用双引号标识符引用（保留中文、转义内部引号防注入）；内置表 `customers/products/orders/order_items` 禁止覆盖；单文件 ≤5MB
- Web 前端顶部「数据接入」面板可直接选数据文件上传、看已建表

```powershell
curl -X POST http://localhost:8000/datasets -F "table=sales" -F "file=@sales.csv"
python -m api.selftest_datasets
```

> 说明：离线 mock 的模板规划只识别内置业务维度；对任意新表的自然语言提问，需配真实 LLM（在线模式）后由模型依据 schema 自由生成 SQL。上传后表结构、`list_schema`/`run_sql` 工具在离线也可见可查。

## Web 前端（可视化 demo）

`web/index.html` 单文件，原生 JS + CSS，**零构建**，由 FastAPI 托管在 `/`：

- 输入问题 → `POST /analyze/async` → 用 `EventSource` 订阅 `/jobs/{id}/events`（SSE）看**实时进度**：规划 / 各子 agent 起止 / HITL / 报告
- 完成 → `GET /jobs/{id}` 取结果，渲染**指标卡** + 拉取 `/reports/{name}` 的 SVG 图表与 markdown 报告（内置极简 markdown 渲染，先转义再套结构，防注入）
- 侧栏**历史任务**（`GET /jobs`），点击可回看
- 设了 `API_KEY` 时，页面填 Key 即可：普通请求走 `Authorization` 头，SSE 走 `?token=`（EventSource 不能带 header）

```powershell
uvicorn api.app:app --port 8000      # 打开 http://localhost:8000/
python -m api.selftest_web           # 页面托管 + 报告/图表可访问自测
```

## 性能/成本 CI 门禁

`eval/gate.py` 跑一组**固定工作负载**（3 个典型问题），对关键量化指标按阈值断言；任一超标即**非零退出**，CI 直接变红。门禁判定逻辑抽成纯函数 `evaluate()`，配 `eval/selftest_gate.py` 单测覆盖通过/失败/SKIP 各分支。

| 断言项 | 默认阈值 | 方向 | 离线行为 |
|---|---|---|---|
| 工具成功率 | `≥ 0.99` | 越高越好 | 照常判定 |
| 单次耗时 p95(ms) | `≤ 20000` | 越低越好 | 照常判定（墙钟） |
| LLM 延迟 p95(ms) | `≤ 30000` | 越低越好 | **SKIP**（无真实 LLM 调用） |
| 总成本(USD) | `≤ 0.10` | 越低越好 | **SKIP**（成本为 0） |

设计要点：**离线模式没有真实 LLM 调用，延迟与成本如实 SKIP、绝不伪造**；工具成功率与墙钟耗时在任何模式下都确定性可判定。配真实模型后在 CI 里注入 Key，延迟与成本两项随即转为实判。

阈值可用环境变量覆盖：`GATE_TOOL_SUCCESS_MIN` / `GATE_RUN_P95_MS` / `GATE_LLM_P95_MS` / `GATE_COST_USD_MAX`。

```powershell
python -m eval.selftest_gate              # 门禁逻辑单测（纯函数分支）
python -m eval.gate                       # 跑固定负载并断言（0 通过 / 1 超标）
$env:GATE_RUN_P95_MS="1"; python -m eval.gate   # 故意收紧阈值 → FAIL 退出码 1，验证 CI 会拦
```

## 简历可写（STAR 压缩版）

> 自研企业级**数据分析 Multi-Agent 系统**：基于 harness 工程范式，实现「规划器 + 上下文隔离的探查子 agent + 汇总器」；探查采用 ReAct tool-calling 循环，工具与决策策略解耦（LLM 在线决策 / 离线确定性策略），并支持 **SQL 执行失败→读取错误→改写重试** 的自纠错；工具层以 MCP Server 暴露只读 SQL 与沙箱代码执行（可插拔后端：进程/容器/远程自动降级，环境变量白名单 + 超时）；引入 HITL 对外发布确认与 OpenTelemetry 全链路追踪；搭建「金标准回归 + 自纠错消融 + LLM-as-judge」评测体系：金标准 **12/12**，故障注入下自纠错使任务成功率由单步 **6.2%** 提升至 **93.8%（+87.5pt，平均 2.1 步修复）**，报告质量 **5/5**。自建全链路 span 轨迹（JSONL，可 OTLP→Jaeger）与 token/成本/延迟（p50/p95）/工具成功率指标采集；并实现 LLM 超时重试、失败自动降级模板、单子问题故障隔离的全链路容错；完成**生产化封装**：FastAPI 服务层（`/analyze /health /reports`，可选 Bearer 鉴权、防路径穿越）、**异步任务系统**（提交即返 job_id → SQLite(WAL) 持久化运行历史 → SSE 流式进度，token/成本按任务差分计量；`TASK_MODE=queue` 时以 SQLite 为队列、原子领取 + 独立 worker 进程横向扩展 + 心跳超时回收卡死任务，实现崩溃恢复）、Dockerfile 非 root + HEALTHCHECK、docker-compose 一键起、GitHub Actions CI（自测 + 评测 + 镜像构建）；支持**多格式自助数据接入**（CSV/TSV/JSON/Excel，编码与分隔符自适应，类型推断建表 + 标识符转义防注入 + 内置表保护）；并交付**零构建可视化前端**（原生 JS + SSE 实时进度 + 指标卡 + 图表 + 报告渲染，随服务托管于 `/`）；另设 **CI 量化门禁**（工具成功率 / 耗时 p95 / LLM 延迟 / 成本阈值断言，超标非零退出，离线如实 SKIP），防止性能与成本回退。

**可量化的点（已在 `python -m eval.run_eval` 实测）：** 金标准 **12/12**；自纠错消融 **单步 6.2% → 93.8%（+87.5pt，平均 2.1 步修复）**；报告质量评审 **5/5**。
