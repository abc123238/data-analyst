# 企业数据分析 Multi-Agent（自动数据分析师 / BI Copilot）

自然语言问一句 → 规划子问题 → 子 agent 并行探查（上下文隔离）→ 沙箱执行取数/绘图 → HITL 确认 → 产出带图表的分析报告。**核心链路零外部依赖（仅 Python 标准库），开箱即跑。**

## 快速开始

```bash
# 1) 直接跑（会自动用标准库生成本地演示库，不联网下载任何数据）
python main.py "近两年营收趋势和各品类占比怎么样" --yes

# 2) 跑统一评测（金标准回归 + 语义错检出 + 报告质量评审）
python -m eval.run_eval

# 2b) 离线回放真实模型录制（无需 API Key，验证对外数字可复现）
python -m eval.run_eval --replay --recordings=eval/recordings/llm.json

# 3) 单独看语义错检出与定向重写（24 条变异 + 12 条正确查询对照）
python -m eval.selfcheck_bench

# 4) 修复循环基准（验证重试与终止条件；数字为构造值，不作能力指标）
python -m eval.repair_bench

# 5) 自纠错自测（错误 SQL → 观察回灌 → 定向重写 / 模板兜底，区分记账）
python -m agents.selftest_repair

# 6) 静态校验自测（语法/列名/笛卡尔积在编译期拦住）
python -m agents.selftest_sqlcheck

# 6b) 自动语义层自测（描述文件解析、按库分流、租户隔离，共 25 项）
python -m semantics.selftest_auto
python -m semantics.selftest_context

# 7) 外部基准（BIRD Mini-Dev，500 题 / 11 个真实库；需先下载数据集，见 docs/07）
python -m eval.bird_bench --all --workers 8
python -m eval.bird_bench --gold        # 用官方标注 SQL 自检评测器（应为 500/500）
python -m eval.bird_bench --gold --mini # 10 题冒烟：每库首题固定子集，无 API 成本
# 前一轮消融（全部落在提示词波动带内，详见 docs/07 第 6.9–6.11 节）
python -m eval.bird_bench --all --repair        # 错误重写 42.4%
python -m eval.bird_bench --all --probe         # 库值探查线索 42.8%（已证伪）
python -m eval.bird_bench --all --probe-empty   # 同措辞无线索 43.2%（归因对照）
python -m eval.bird_bench --all --vote          # 三候选投票 43.4%，oracle 52.2%
# 带对照的增益（语义块 p=0.146 未达显著；验证器显著，详见 6.12–6.13）
python -m eval.bird_bench --all --semantic        # 语义块 45.0%
python -m eval.bird_bench --all --semantic-empty  # 同模板无语义块 42.0%（净 +3.0pt）
python -m eval.bird_bench --all --verify          # 51.8%，同批投票 48.0%，oracle 57.8%
# 配对显著性（McNemar，精确双侧）：验证器 vs 同批投票 p=0.0054（显著）；
# 语义块净 +3.0pt p=0.146（未达显著）——见 RESULTS §5.1
python -m eval.bird_mcnemar reports/bird_once.json reports/bird_semantic.json \
    reports/bird_vote.json reports/bird_verify.json --intra-verify reports/bird_verify.json

# 7b) 真实数据案例（Chinook 音乐商店库，~1MB，走外部库 free-query 路径；需 API Key）
mkdir -p data/chinook && curl -L -o data/chinook/Chinook_Sqlite.sqlite \
  https://cdn.jsdelivr.net/gh/lerocha/chinook-database@master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite
./.venv/Scripts/python.exe scripts/chinook_case.py --out eval/runs/chinook_case_20261211.md

# 7c) 规划层评测（44 题；关键词基线离线可跑，LLM/提示消融需 API Key）
python -m eval.planner_bench                # 关键词基线（无 API 成本）
python -m eval.planner_bench --llm          # 加在线规划器
python -m eval.planner_bench --prompt-fix   # 加最小化提示消融

# 7d) 工具协议 A/B（JSON 文本动作 vs 原生 function calling；同一 ReAct 循环与任务集）
python -m eval.protocol_bench               # 全量 40 题 × 2 协议（需 API Key）
python -m eval.protocol_bench --limit 6     # 冒烟；逐题进度落盘，检查点可续跑

# 8) 容错自测（策略崩溃/工具报错/未知工具/LLM 失败降级）
python -m agents.selftest_fault

# 9) 指标管线自测（模拟 LLM 调用，验证 token/成本/延迟聚合）
python -m telemetry.selftest

# 10) 工程化质量门禁（离线、秒级：lint + 类型 + 单测覆盖率）
pip install -r requirements-dev.txt
ruff check .                        # 0 error
mypy                                # 生产范围 48 模块 0 error
pytest --cov --cov-report=term      # 67 项，覆盖率 23.38%（门槛 22%）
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
  react.py           通用 tool-calling 循环 + LLMPolicy/NativeToolPolicy/ScriptedPolicy（策略可替换）
  toolkit.py         工具注册表：run_sql / run_python / list_schema
  planner.py         规划智能体：LLM 出计划，回退关键词规划
  explorer.py        探查子 agent：每子问题跑独立工具循环，上下文隔离
  reporter.py        汇总智能体：聚合摘要 + 沙箱绘图 + 出报告
  verify.py          结果不变量校验：守恒/量级/覆盖/计数，抓「能跑但算错」的语义错
  sqlcheck.py        静态校验：EXPLAIN 编译期拦语法/列名/笛卡尔积
  selftest_repair.py 自纠错自测：错误 SQL → 观察回灌 → 定向重写 / 模板兜底
  selftest_fault.py  容错自测：策略崩溃/工具报错/未知工具/LLM 降级
semantics/           指标口径唯一真值源（JSON，零依赖）+ 外部库自动语义层
  metrics.json       指标定义、维度、join 基数、枚举值、时间窗规则
  loader.py          prompt_block() 注入提示词 / truth_context() 供断言取基准
  auto.py            解析 database_description/*.csv 生成按题裁剪的语义块；
                     无描述文件时从 SQLite 抽值域/外键兜底
  context.py         按库分流：内置库走 metrics.json，外部库走描述/值域；
                     租户可见表复用 tools.db 白名单
  selftest_auto.py / selftest_context.py  自动语义层 25 项本地自测
skills/              SKILL.md 渐进加载（规划只看索引，用到才读正文）
  loader.py
  overview/SKILL.md
  revenue-trend/SKILL.md
  category-breakdown/SKILL.md
  region-analysis/SKILL.md
tests/               pytest 单测（67 项，离线）：ReAct/协议策略/规划/断言/技能/统计/脱敏/HITL/OTel
pyproject.toml       ruff / mypy / pytest / coverage 配置（生产范围类型门禁 + lint 规则集）
requirements-dev.txt 质量门禁工具链（pytest + pytest-cov + ruff + mypy，锁版本）
tools/
  db.py              只读 SQL + 风险分级（危险语句拒绝）
  pyexec.py          沙箱执行 Python
  mcp_servers.py     把工具暴露为标准 MCP server（可选，pip install mcp）
sandbox/
  executor.py        可插拔沙箱：process(零依赖) / docker(容器真隔离) / e2b(远程)；demo 自动降级，企业模式强制强隔离
  selftest_backend.py 沙箱后端自测：process 执行 + demo 后端选择/自动降级
telemetry/
  otel.py            轨迹(JSONL)+指标(counters/histograms)采集；装了 OTel 且配 OTLP 则实时导出
  selftest.py        指标管线自测（token/成本/延迟）
  traces/            span 轨迹 JSONL（含 parent_id 父子链、耗时、状态）
  metrics.json       指标汇总（token/成本/延迟直方图/工具调用/成功率）
hitl/gate.py         人在回路闸门：危险/发布动作前人工确认
llm/client.py        标准库 urllib 实现，兼容 OpenAI 协议网关（chat / chat_tools）
eval/
  run_eval.py        统一评测：① 金标准回归 ② 语义错检出 ③ 报告质量评审
  selfcheck_bench.py 语义错检出与定向重写：变异集召回/误报 + 盲改对照
  repair_bench.py    修复循环基准：故障注入，验证重试与终止条件（构造值，不作能力指标）
  judge.py           LLM-as-judge 报告评分（离线规则兜底）
  bird_bench.py      外部基准：BIRD Mini-Dev 500 题，执行准确率 EX（唯一有外部效度的指标）
  bird_mcnemar.py    BIRD 配对显著性：逐题 2x2 + 精确 McNemar + 逐题工件 CSV
  planner_bench.py   规划层评测：技能集合 exact / 微平均 P-R-F1 / 配对 McNemar（关键词 vs LLM）
  protocol_bench.py  工具协议 A/B：JSON 文本动作 vs 原生 function calling（逐题配对 McNemar，token/成本/耗时对比）
  fixtures/          离线夹具：10 题配对样本，锁定 McNemar 计算口径
  runs/              评测证据：BIRD/McNemar/Chinook 案例工件与日志
  golden.json        金标准问题集
scripts/
  record_golden.py   录制真实模型结果，供离线回放
  chinook_case.py    真实数据案例：Chinook 外部库端到端 + 独立参考 SQL 复核
api/
  app.py             FastAPI 服务：create_app()，全端点鉴权/租户隔离；/health /analyze /analyze/async /jobs /ticket /events /datasets /reports
  deps.py            鉴权依赖：Bearer/API_KEY → Principal，RBAC、SSE ticket、限流
  service.py         纯逻辑封装（无 FastAPI 依赖），TestClient 可直测
  jobs.py            异步任务：SQLite(WAL) 存 jobs+job_events；inline 线程池 / queue 可领取队列；事件先落库再置终态；按租户过滤
  selftest_api.py    HTTP 同步链路自测
  selftest_jobs.py   异步任务全链路自测（提交→轮询→SSE→历史）
  selftest_web.py    Web 页面托管 + 报告/图表可访问自测
  datasets.py        数据接入(CSV/TSV/JSON/Excel)：解析→类型推断→版本化建表（逻辑视图），列名安全引用，保护内置核心表
  selftest_datasets.py 数据接入自测（类型推断/列表/保护表/注入拦截）
workers/
  runner.py          独立任务消费进程：原子领取 queued 任务执行，启动/周期回收卡死任务（多进程横向扩展）
  selftest_queue.py  队列模式自测：原子领取 / 崩溃回收 / worker 端到端 / queue 模式
enterprise/          企业化能力（全部标准库实现，demo 模式零负担）
  settings.py        双模式配置 + 企业模式 fail-closed 校验
  db.py              app.db：tenants/users/tokens/audit_log/quotas/rate_events
  auth.py            PBKDF2 口令、不透明 Token（只存哈希）、HMAC 短时 SSE ticket、首启管理员
  rbac.py            Principal + admin/analyst/viewer 权限矩阵
  audit.py           请求/动作审计（detail 自动脱敏，绝不落 Token）
  redact.py          PII 脱敏：邮箱/手机/证件/银行卡 + 敏感列掩码
  quota.py           每租户 Token/成本硬上限（BudgetGuard 接入 LLM 客户端）
  ratelimit.py       滑动窗口限流（跨进程落 app.db）
  retention.py       保留期清理：超期任务/事件/报告
  cli.py             管理 CLI：create-tenant/user/token、revoke、sweep
  selftest_*.py      auth / isolation / mode / redact / audit / governance 自测
storage/             外部化存储（接口 + 适配器）
  interfaces.py      JobRepository / DatasetStore / ObjectStore Protocol
  factory.py         按 env 选后端；缺驱动抛 StorageUnavailable
  pg.py              Postgres 适配器（FOR UPDATE SKIP LOCKED；schema-per-tenant）
  objects_local.py   本地对象存储（路径穿越校验）
  objects_s3.py      S3 适配器（惰性 boto3）
  migrations.py      启动迁移
  selftest_adapters.py 适配器契约自测（PG/S3 缺依赖时 SKIP）
web/index.html       最小可视化前端（原生 JS + SSE，零构建）：实时进度 + 指标卡 + 图表 + 报告渲染 + 历史
Dockerfile           生产镜像（非 root 用户 + HEALTHCHECK，uvicorn 启动）
docker-compose.yml   api + 可选 jaeger 一键起
requirements-api.txt / requirements-optional.txt  可选依赖（FastAPI / MCP、OTel、E2B）
.github/workflows/ci.yml   CI：quality（ruff/mypy/pytest）+ 自测 + 评测回归 + 回放 + 镜像构建
```

## 2026-Q4 热点能力落点

| 热点能力 | 本项目的落点 |
|---|---|
| agent loop | `agents/react.py`：ReAct tool-calling 循环，策略与工具执行解耦；在线 LLM 决策、离线 Scripted 策略跑同一套循环，带最大步数与终止条件。原生 function calling（`NativeToolPolicy` + `LLM.chat_tools`）与 JSON 文本动作走同一循环做 A/B：协议合法率 100%，但 40 题配对正确率无显著差异、成本 +74%，未上线（`eval/protocol_bench.py`） |
| 语义层 | `semantics/metrics.json`：指标口径（营收=SUM(amount) WHERE status='completed'）、维度与 join 基数、枚举值、时间窗规则的唯一真值源；`prompt_block()` 注入提示词约束生成，`truth_context()` 供结果断言取基准——生成与校验共用一份定义，不漂移。`semantics/auto.py` + `context.py` 让外部库/上传数据集自动获得语义块：优先读 `database_description/*.csv` 的人工列含义与代码值，没有则从 SQLite 抽值域/外键兜底；`runtime/loop.py` 按库分流，内置库行为不变，外部库改走 `free-query` 通用查询，不再硬注入零售口径 |
| SQL 静态校验 | `agents/sqlcheck.py`：执行前用 SQLite `EXPLAIN` 编译语句（不执行）拦语法/表名/列名/函数名错，并检测隐式笛卡尔积；命中即返回错误观察，省掉一次模型往返 |
| SQL 自纠错 | 分三层：编译期拦结构性错（`sqlcheck`）→ 结果不变量抓「能跑但算错」的语义错（`agents/verify.py`：守恒/量级/覆盖/计数）→ 带偏差定向重写（`explorer._rewrite`），模板仅作最后兜底。finding 用 `repair_mode` 区分 `repaired`/`fellback`，**模板兜底不计入模型修复** |
| 全链路容错 | LLM 超时+指数退避重试；策略崩溃→降级结束；工具/未知工具报错→观察回灌不崩；**LLM 失败自动回退模板策略**；单子问题失败隔离不拖垮整体 |
| subagent 上下文隔离 | `agents/explorer.py`：每个子 agent 跑自己的工具循环，只拿自己的子问题+schema+技能正文，原始大结果不回流主上下文，只返回摘要（`react._shrink` 对回灌观察截断） |
| SKILL.md 渐进加载 | `skills/loader.py`：规划阶段只读 name/description，实际用到才 `load()` 全文 |
| MCP 工具层 | `tools/mcp_servers.py`：db / py 两个 FastMCP server（只读 SQL、沙箱执行） |
| sandbox | `sandbox/executor.py`：可插拔后端 process/docker/e2b；docker 容器 `--network=none --memory --cpus --read-only` 真隔离；demo 不可用自动降级 process，企业模式强制 docker/e2b、缺则 fail-closed；环境变量白名单（不泄漏 Key）、超时、SQL 只读连接+限行 |
| eval flywheel | `eval/run_eval.py`：① 金标准回归（36 条 / 6 类，含 6 条留出，按 dims 逐维度比对独立真值，双路交叉校验）② 语义错检出与定向重写（24 条语义变异、7 类错误族：检出 **24/24**（Wilson 95% 下界 **86.2%**）、正确查询误报 **0/12**（上界 **24.3%**）；带偏差重写 **19/24** vs 盲改 **6/24**，首组 8 条 **8/8** vs **3/8**）③ 报告质量评审（双口径：离线规则 rubric 均值 5.00/5；在线 LLM-as-judge 均值 4.31~4.44/5、≥4 分 33~36/36（4 次））；`scripts/record_golden.py` 录制真实模型结果、`python -m eval.run_eval --replay --recordings=eval/recordings/llm.json` 离线回放（无 Key）；`eval/planner_bench.py` 规划层 44 题三模式配对（exact 33/36/40，McNemar p=0.09~0.55 未达显著）；`eval/protocol_bench.py` 工具协议 A/B（JSON 文本动作 vs 原生 function calling，40 个子任务逐题配对）：最终数据正确 **39/40 vs 36/40**（McNemar p=0.25），原生协议合法 **226/226** 但成本 **+74%**（$0.0518 → $0.0902），**未上线**。`eval/repair_bench.py` 仅作修复循环的终止条件测试，其成功率是作者预写 SQL 序列的构造值，**不作为能力指标** |
| 外部基准 | `eval/bird_bench.py`：BIRD Mini-Dev **500 题 / 11 个真实跨领域库**。单轮基线 **41.4%**（207/500），`--gold` 用官方标注 SQL 自检评测器得 **500/500**；`--mini` 固定 10 题冒烟子集。官方列描述语义块 `--semantic` **45.0%**（同模板对照 42.0%，净 **+3.0pt**，配对 McNemar **p=0.146 未达显著**）；`--verify` 语义块 + 4 候选 + 验证器 **51.8%**（259/500，同批多数投票 48.0%，净 **+3.8pt**，McNemar **p=0.0054**，oracle 57.8%；vs 单轮 p<0.0001）。前一轮四种消融（`--repair`/`--probe`/`--probe-empty`/`--vote`）**全部落在提示词波动带内，不算增益**。与自造库 36/36 相差 **58pt**，这个差距才是「自测满分」的虚高幅度；`eval/bird_mcnemar.py` 负责配对检验与逐题工件 |
| OTel tracing | `telemetry/otel.py`：pipeline/planner/explorer/reporter/tool/llm 全链路 span（父子链、耗时、状态）落 JSONL；配 `OTEL_EXPORTER_OTLP_ENDPOINT` 即实时发往 Jaeger |
| Metrics | token / 成本 / 延迟直方图 / 工具调用成功率 → `metrics.json`；`record_llm` 从 API usage 采集 |
| HITL | `hitl/gate.py` + `runtime/loop.py`：报告发布前过闸；交互式 y/N，非交互默认拒绝，`--yes`/`HITL=auto` 显式放行 |
| 异步任务/流式 | `api/jobs.py`：提交即返 job_id，进度事件落 SQLite(WAL)；`/jobs/{id}/events` 用 SSE 回放+跟随，`/jobs` 持久化运行历史；`TASK_MODE=queue` 时 SQLite 即队列，`workers/runner.py` 原子领取执行，可多进程横向扩展 + 心跳超时回收卡死任务 |
| 可视化前端 | `web/index.html`：原生 JS + `EventSource`(SSE) 实时进度，指标卡 + SVG 图表 + 极简 markdown 渲染，走 `/analyze/async → /jobs/{id}/events → /jobs/{id}` 完整异步链路；零构建、随服务托管于 `/` |
| 数据接入 | `api/datasets.py`：CSV/TSV/TXT/JSON/Excel(xlsx·xls) 上传→按魔数分流解析、编码/分隔符自适应→类型推断(INTEGER/REAL/TEXT)→建表；表名白名单 + 列名双引号转义防注入 + 保护内置核心表；分析链按 live schema 自动可见 |
| 性能/成本门禁 | `eval/gate.py`：固定负载按阈值断言 工具成功率 / 单次耗时 p95 / LLM 延迟 p95 / 总成本，超标非零退出进 CI；离线无真实 LLM 时延迟与成本如实 SKIP |
| 工程化质量门禁 | `ruff`（E4/E7/E9/F/I/W，**0 error**）+ `mypy`（生产范围 **48 模块 0 error**，eval/selftest 不纳入）+ `pytest`（**67 项**离线单测，覆盖率 **23.38%**，门槛 22%，omit 包内自测脚本）；CI 独立 `quality` job |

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
- 进程后端有 AST 预检（拒 `socket/subprocess/ctypes/eval` 等）；企业模式默认（或 `SANDBOX_REQUIRE_ISOLATION=1`）不可用即拒绝，不静默降级。
- 企业模式强制 Postgres/S3/鉴权/PII 脱敏/强隔离，启动校验缺失即退出；审计 detail 自动脱敏，Token 只存哈希。
- 企业模式已把 docker/e2b 设为硬依赖；要更高隔离可换 gVisor / Firecracker，并在 MCP server 前置鉴权。

## 生产化（服务化 + 容器 + CI）

**沙箱可插拔**（`SANDBOX_BACKEND` 切换；demo 不可用自动降级 `process`，企业模式只允许 `docker/e2b`，缺则拒绝启动/运行）：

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
- 设计要点：进度事件先落库再置终态（SSE 不漏尾事件）；token/成本/span 用 `run_scope()` 任务作用域累加，并发任务不串数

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

`Dockerfile` 非 root 用户运行 + `HEALTHCHECK` 探活；`.github/workflows/ci.yml` 分 job 执行：`quality`（ruff + mypy + pytest --cov，秒级）+ 全部自测 + 评测回归 + 无 Key 回放 + Postgres 适配器 + 镜像构建。

## 企业模式（身份 / 隔离 / 外部化存储 / 强治理）

默认 **demo** 保持零依赖、开箱即跑；设 `ENTERPRISE_MODE=1` 后强制企业配置，**缺项拒绝启动**（fail-closed，绝不静默降级）。四个替换：

| 旧假设 | 企业能力 |
|---|---|
| 信任所有输入 | **强隔离**：企业模式启动即校验 docker/e2b，运行期拒绝降级到 process（无需额外变量）；进程后端另加 AST 预检（拒 socket/subprocess/ctypes/eval 等） |
| 单一 `API_KEY` | **身份**：租户/用户/角色、PBKDF2 口令、不透明 Token（只存 SHA-256）、HMAC 短时 SSE ticket、RBAC（admin/analyst/viewer）+ 审计 |
| 本地 SQLite | **外部化存储**：`JobRepository` / `DatasetStore` / `ObjectStore` 接口；默认 SQLite+本地文件，企业切 Postgres（`FOR UPDATE SKIP LOCKED`、schema-per-tenant）+ S3；驱动惰性加载 |
| 本地文件、无治理 | **强治理**：审计、LLM 出站前 PII 脱敏、每租户 Token/成本硬上限、限流/在途上限、保留期清理、**非破坏性版本化上传** |

**端点变化**：所有端点按租户鉴权与过滤；`/reports/{name}` 需 Bearer 且只看本租户；`POST /jobs/{id}/ticket` 签发 60s SSE ticket，`/jobs/{id}/events?ticket=` 订阅（不再把长效 Token 放进 URL）；`/datasets` 上传/列表按租户命名空间隔离并做版本化（物理表 `data__<tenant>__<table>__vN` + 逻辑 VIEW，重复上传不覆盖）。

```powershell
# 1) 本机 demo 全量自测（零外部服务）
python -m api.selftest_api; python -m api.selftest_jobs; python -m api.selftest_web
python -m api.selftest_datasets; python -m workers.selftest_queue
python -m enterprise.selftest_auth; python -m enterprise.selftest_redact
python -m enterprise.selftest_audit; python -m enterprise.selftest_governance
python -m enterprise.selftest_mode; python -m enterprise.selftest_isolation
python -m storage.selftest_adapters

# 2) 身份管理（demo 即可用 AUTH_MODE=enforce 演练多租户；企业模式换 PG/S3）
python -m enterprise.cli bootstrap --user admin --password '...'
python -m enterprise.cli create-user --tenant a --user alice --role analyst
python -m enterprise.cli create-token --tenant a --user alice

# 3) 企业栈（需 Docker）：Postgres + MinIO + 企业 API
docker compose --profile enterprise up
# 缺少 AUTH_SECRET / DATABASE_URL / OBJECT_STORE_BUCKET 等任一项时启动即失败
```

环境变量全表见 [`.env.example`](.env.example)。企业依赖另装 `pip install -r requirements-enterprise.txt`（`psycopg` / `boto3`），**不写入** `pyproject.toml`，核心链路仍零依赖。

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

在线实测（2026-12-04，DeepSeek）：`latency_bench` 50 次调用均值 660ms / 中位 599ms / p95 864ms；`gate` 固定 3 问题负载工具成功率 1.000、整条链路 p95 12.8s、LLM 延迟 p95 3.5s（19 次调用，15.8k 输入 / 4.0k 输出 token）。成本未配单价时记 0，token 用量照实采集。

阈值可用环境变量覆盖：`GATE_TOOL_SUCCESS_MIN` / `GATE_RUN_P95_MS` / `GATE_LLM_P95_MS` / `GATE_COST_USD_MAX`。

```powershell
python -m eval.selftest_gate              # 门禁逻辑单测（纯函数分支）
python -m eval.selftest_suite             # 评测集完整性（分类/留出/故障矩阵/归因）
python -m eval.latency_bench              # LLM 延迟抽样（默认 50 次，离线如实 SKIP）
python -m eval.gate                       # 跑固定负载并断言（0 通过 / 1 超标）
$env:GATE_RUN_P95_MS="1"; python -m eval.gate   # 故意收紧阈值 → FAIL 退出码 1，验证 CI 会拦
```

在线模式（配了 LLM）下 `run_eval` 会**逐份**调用 LLM-as-judge，并在输出里单列「LLM 评审」分榜；`--replay` 离线回放强制使用规则 rubric，两个口径不再混在一起。规则分与 LLM 分的均值、≥4 分比例分别统计，低于 4 分的报告会连裁判理由一起打出来。

```powershell
$env:LLM_TEMPERATURE="0"                  # 跑分必须固定温度，否则同一份代码分数会漂
python -m eval.run_eval                   # 在线：金标准 36/36，LLM 评审 4.31~4.44/5（≥4 分 33~36/36，4 次）
```

在线评测不是装饰：首次跑出来只有 **3.47/5（≥4 分 19/36）、金标准 28/36**，暴露了三个真 bug——趋势 SQL 被擅自加日期过滤把 24 个月查成 4 个月、区域 SQL 漏 `status='completed'` 把退款单算进营收、报告表格截断到 12 行却按 24 个月下结论（裁判判为杜撰）。修完回到 36/36、约 4.4/5（固定温度四次复跑 4.44/4.44/4.42/4.31，≥4 分 36/35/35/33），逐次成本与低分题原因见 `RESULTS.md` 第 3 节，细节见 `docs/07-evaluation.md` §4.3。

## 简历可写（STAR 压缩版）

> 自研企业级**数据分析 Multi-Agent 系统**：基于 harness 工程范式，实现「规划器 + 上下文隔离的探查子 agent + 汇总器」；探查采用 ReAct tool-calling 循环，工具与决策策略解耦（LLM 在线决策 / 离线确定性策略），并支持 **SQL 执行失败→读取错误→改写重试** 的自纠错；工具层以 MCP Server 暴露只读 SQL 与沙箱代码执行（可插拔后端：demo 自动降级，企业模式强制容器/远程、缺则 fail-closed，环境变量白名单 + 超时）；引入 HITL 对外发布确认与 OpenTelemetry 全链路追踪；搭建「金标准回归 + 语义错检出 + 报告质量评审」评测体系：金标准 **36/36（6 类 × 6，含 6 条留出）**，语义错检出 **24/24（Wilson 95% 下界 86.2%；正确查询误报 0/12）**、带偏差定向重写 **19/24**（盲改仅 6/24；首组 8 条 8/8 vs 3/8），36 份报告双口径质量分（离线规则 rubric **5.00/5**、在线 LLM-as-judge **约 4.3–4.4/5，≥4 分 33–36/36，4 次**）。自建全链路 span 轨迹（JSONL，可 OTLP→Jaeger）与 token/成本/延迟（p50/p95）/工具成功率指标采集；并实现 LLM 超时重试、失败自动降级模板、单子问题故障隔离的全链路容错；完成**生产化封装**：FastAPI 服务层（`/analyze /health /reports`，Bearer/RBAC 鉴权 + 租户隔离、防路径穿越）、**异步任务系统**（提交即返 job_id → SQLite(WAL) 持久化运行历史 → SSE 流式进度，token/成本按任务作用域计量；`TASK_MODE=queue` 时以 SQLite 为队列、原子领取 + 独立 worker 进程横向扩展 + 心跳超时回收卡死任务，实现崩溃恢复）、Dockerfile 非 root + HEALTHCHECK、docker-compose 一键起、GitHub Actions CI（独立 quality job：ruff 0 error、mypy 生产 48 模块 0 error、pytest 67 项离线单测与覆盖率门槛；另跑自测 + 评测 + 无 Key 回放 + Postgres + 镜像构建）；支持**多格式自助数据接入**（CSV/TSV/JSON/Excel，编码与分隔符自适应，类型推断建表 + 标识符转义防注入 + 内置表保护）；并交付**零构建可视化前端**（原生 JS + SSE 实时进度 + 指标卡 + 图表 + 报告渲染，随服务托管于 `/`）；另设 **CI 量化门禁**（工具成功率 / 耗时 p95 / LLM 延迟 / 成本阈值断言，超标非零退出，离线如实 SKIP），防止性能与成本回退。

**可量化的点（已在 `python -m eval.run_eval` 实测）：** 金标准 **36/36（6 类各 6/6，含 6 条留出）**；语义错检出 **24/24（Wilson 95% 下界 86.2%）、正确查询误报 0/12（上界 24.3%）**，带偏差定向重写 **19/24**（盲改对照 6/24；首组 8 条 8/8 vs 3/8）；报告质量双口径——**离线规则 rubric 均值 5.00/5（按维度核对真值，非模板凑分）、在线 LLM-as-judge 均值 4.31–4.44/5（≥4 分 33–36/36，4 次，DeepSeek，`LLM_TEMPERATURE=0`）**。
