# 结果与复现（Results & Reproducibility）

> 本文件记录对外引用的数字、口径与复现方式。数字必须带口径：模型、温度、日期、成本。
> 最后更新：2026-12-11。

## 1. 环境

| 项 | 值 |
| --- | --- |
| 模型 | deepseek-chat（OpenAI 兼容网关 `https://api.deepseek.com/v1`） |
| 温度 | `LLM_TEMPERATURE=0`（`.env.example` 已固定，跑分不许漂） |
| Python | 3.12（项目 venv） |
| 数据 | 内置演示库：434 完成订单 / 24 个月 / 4 张表（固定种子，可复现） |

## 2. 金标准回归（录制 → 离线回放）

| 项 | 结果 |
| --- | --- |
| 录制 | 36/36 条成功 → `eval/recordings/llm.json`（198 KB） |
| 回放 | 金标准 **36/36**（dev 30/30，holdout **6/6**）；规则 rubric **5.00/5**（≥4 分 36/36）；总评 **PASS** |
| 调用成本 | 203 次 LLM 调用；212,960 输入 + 53,081 输出 token；**$0.0447**（按 `.env` 单价）；耗时 **215.8s**；延迟 p50 1.0s / p95 3.5s |

复现命令：

```bash
# 1) 用真实模型录制（需要 LLM_API_KEY；温度固定 0）
python scripts/record_golden.py --llm

# 2) 离线回放（不需要 API Key，不执行流水线）
python -m eval.run_eval --replay --recordings=eval/recordings/llm.json
```

注意：回放强制使用规则 rubric（离线口径），不调用 LLM 裁判；在线 LLM-as-judge 分数见第 3 节，重跑需要 API Key。

## 3. 在线全链路评测（LLM 裁判）

### 3.1 固定温度 0 的三次复跑（2026-12-11）

| 指标 | 第 1 次 | 第 2 次 | 第 3 次 |
| --- | --- | --- | --- |
| 金标准 | 36/36（留出 6/6） | 36/36（留出 6/6） | 36/36（留出 6/6） |
| 语义错检出 | 8/8（旧 8 条集；误报 0/4） | 8/8（旧 8 条集；误报 0/4） | 8/8（旧 8 条集；误报 0/4） |
| LLM 裁判均值 | **4.44/5** | **4.44/5** | **4.42/5** |
| ≥4 分 | **36/36** | **35/36** | **35/36** |
| 总评 | PASS | FAIL（1 份 3/5） | FAIL（1 份 3/5） |
| LLM 调用 | 234 次 | 237 次 | 238 次 |
| token（入+出） | 234,677+53,562 | 237,214+52,438 | 239,964+52,204 |
| 成本 | $0.0479 | $0.0479 | $0.0482 |
| 延迟 p50 / p95 | 1.69s / 4.96s | 0.98s / 3.10s | 1.11s / 3.48s |

三次合计约 **$0.144**；完整日志在 `eval/runs/online_temp0_run{1,2,3}_20261211.log`。当时变异集为 8 条；Day 3-4 扩到 24 条后检出 24/24，见第 4 节。

结论：金标准与语义错检出三次全稳；**裁判均值 4.42–4.44/5，≥4 分 35–36/36**。两次 FAIL 均来自单份报告的软质量问题——一次是「2024 年以来业绩有起色吗」未给出明确判断、只罗列趋势；一次是「分类占比」只点了首位品类、未覆盖全部品类。金标准与数据断言不受影响；门禁要求 36 份全部 ≥4 分，是刻意从严。

### 3.1b 第 4 次观测：Day 10 后在线回归（2026-12-11）

Day 10 补齐 overview/region-analysis 的 SKILL.md、落地质量门禁后，用同一配置（deepseek-chat，温度 0）复跑一次在线评测确认无回归：

| 项 | 结果 |
| --- | --- |
| 金标准 | **36/36（留出 6/6）**——与三次基线一致 |
| 语义错检出 | **24/24，误报 0/12**（当前 24 条集） |
| LLM 裁判 | **4.31/5，≥4 分 33/36** |
| 总评 | FAIL（3 份 3/5） |
| LLM 用量 | 253 次调用，261,445+58,549 token，$0.0530，p50 1.16s / p95 3.65s |

3 份低分全部是解释完整性类（同比口径未说明、品类占比未列全、综合题结论偏弱），裁判明确「数据与真值一致、无杜撰」，且不落在本次 skills 变更影响的维度（overview 不进在线探查、region 题不在低分内）——归因为 LLM-as-judge 评分抖动。均值较基线低 0.11–0.13，**对外口径扩为「约 4.3–4.4/5，≥4 分 33–36/36（4 次）」**；单份 <4 即 FAIL 的门槛下四次中三次 FAIL，与既往记录一致。日志：`eval/runs/run_eval_online_day10_20261211.log`。

### 3.2 首跑基线（未固定温度，实际 0.2）

| 项 | 结果 |
| --- | --- |
| 金标准 | 36/36（留出 6/6） |
| 语义错检出 | 8/8（旧 8 条集；正确查询误报 0/4） |
| LLM 裁判 | **4.42/5**，≥4 分 **35/36** |
| 总评 | FAIL（1 份 3/5） |

对外口径：**「约 4.3–4.4/5，≥4 分 33–36/36（4 次，DeepSeek deepseek-chat，温度 0）」**。不要写死「4.44/5、36/36」，也不要隐瞒「四次中三次 FAIL」——这正是固定温度与多次复跑要暴露的波动。

## 4. 语义错检出（24 变异 + 12 对照）

离线确定性判定（结果不变量，不看 SQL 文本），2026-12-11：

| 指标 | 结果 | Wilson 95% CI |
| --- | --- | --- |
| 变异检出 | **24/24** | [86.2%, 100%] |
| 正确查询误报 | **0/12** | [0%, 24.3%] |

错误族混淆矩阵：截断 7/7、口径 6/6、量纲 4/4、重复 2/2、契约 2/2、计数 2/2、空结果 1/1。

在线修复层（deepseek-chat，温度 0，单次运行，日志 `eval/runs/selfcheck24_20261211.log`）：

| 层 | 结果 |
| --- | --- |
| 带偏差定向重写 | **19/24 = 79%**（Wilson 95% CI [60%, 91%]） |
| 盲改对照 | **6/24 = 25%**（Wilson 95% CI [12%, 45%]） |
| 自检信号增益 | **+54pt** |
| 首组 8 条（与历史口径可比） | 重写 **8/8**，盲改 **3/8** |

5 条未改对的用例都是诊断提示覆盖不足的类型：按季度聚合、`HAVING` 砍月份、区域过滤、按客户去重计数、不存在的枚举值（`status='paid'`）。结论：**检出 24/24 不等于修复 24/24**——修复上限由提示的方向性决定。

复现：

```bash
python -m eval.selfcheck_bench --offline   # 只跑检出层，无需 API Key
python -m eval.selfcheck_bench             # 加在线重写/盲改，需 LLM_API_KEY
```

注意：Wilson 区间把 24 条变异视为错误总体的样本，用于量化小样本的不确定性，不是对线上准确率的保证。

## 5. 外部基准（BIRD Mini-Dev）

见 [docs/07-evaluation.md](docs/07-evaluation.md) 第六节（2026-12-10，deepseek-chat，temperature=0）：

- 单轮基线 EX **41.4%**（207/500）
- 官方列描述语义块 **45.0%**（同模板对照 42.0%，净 +3.0pt）
- 语义块 + 4 候选 + 验证器 **51.8%**（同批多数投票 48.0%，净 +3.8pt）

### 5.1 配对 McNemar 检验（Day 5）

同一批 500 题、按 `question_id` 逐题配对（`eval/bird_mcnemar.py`，exact 双侧检验）：

| 对比 | ΔEX | 改对 / 改错 | 精确 p |
| --- | --- | --- | --- |
| once → semantic-empty（仅换模板） | +0.6pt | 29 / 26 | 0.788 |
| once → semantic（模板 + 语义块） | +3.6pt | 58 / 40 | 0.085 |
| semantic-empty → semantic（**净语义块**） | +3.0pt | 54 / 39 | **0.146** |
| once → vote（3 候选投票） | +2.0pt | 27 / 17 | 0.174 |
| once → verify（组合） | +10.4pt | 84 / 32 | **<0.0001** |
| majority → verify（**净验证器**，同候选集） | +3.8pt | 31 / 12 | **0.0054** |

结论：**验证器增益统计显著，语义块方向为正但未达 0.05**。措辞波动带内的小改动（+2.0pt 投票）也确认不显著——这正是「+1pt 必须配对照 + 配对检验」的实证依据。

逐题工件（入库）：`eval/runs/bird_per_question_20261211.csv`（500 行 × 20 列，含各模式 ok/why/oracle 与相对基线状态）；完整输出：`eval/runs/bird_mcnemar_20261211.log`。

评测器自检：`--gold` 在 90s 查询超时下 **500/500**（日志 `eval/runs/bird_gold_500_20261211.log`）。8 并发、20s 超时下曾出现 497/500——3 条重查询被并发争抢误伤，单独跑仅需 6–15s；预测侧仍保持 20s 超时，超时计入失败，属于评测口径。

数据集 800MB 不入库，按 docs/07 下载后运行：

```bash
python -m eval.bird_bench --gold --mini       # 10 题冒烟（固定子集，无 API 成本）
python -m eval.bird_bench --gold              # 评测器自检，应 500/500
python -m eval.bird_bench --all --workers 8   # 单轮基线
python -m eval.bird_mcnemar reports/bird_once.json reports/bird_semantic.json \
    reports/bird_vote.json reports/bird_verify.json \
    --intra-verify reports/bird_verify.json --csv eval/runs/bird_per_question.csv
```

## 6. 真实数据案例（Chinook）

离开自造零售库的端到端冒烟：公开音乐商店库 Chinook（11 表 / 412 发票 / 2021-01 ~ 2025-12，~1MB，不入库），走外部库分流（`auto:sqlite_values` 语义块 → `plan_external` → free-query 单轮 ReAct）。每题用一条独立参考 SQL 复核，结果等价判定复用 `eval.bird_bench.same_result`（行数一致、顺序无关、数值容差 1e-4）。

| 题目 | 考察点 | 复核 |
| --- | --- | --- |
| 国家营收 Top10（去重客户数） | 单表聚合 + Top-N + COUNT(DISTINCT) | ✅ 10/10 行 |
| 2024 年月度营收 | 真实日期格式（`'YYYY-MM-DD 00:00:00'`）+ 月份聚合 | ✅ 12/12 行 |
| 品类销售额 Top10 | 三表 JOIN + 行项目金额口径 | ✅ 10/10 行 |

合计：**3/3**；6 次 LLM 调用；11,174 + 989 token；**$0.0018**；端到端 7.5s（deepseek-chat，温度 0，2026-12-11）。工件：`eval/runs/chinook_case_20261211.md`（三题生成 SQL、结论与表格）与同名 `.log`。

复现：

```bash
mkdir -p data/chinook && curl -L -o data/chinook/Chinook_Sqlite.sqlite \
  https://cdn.jsdelivr.net/gh/lerocha/chinook-database@master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite
./.venv/Scripts/python.exe scripts/chinook_case.py --out eval/runs/chinook_case_20261211.md
```

说明：3/3 是「案例题」的端到端冒烟，不是准确率——题目少且由本人出题，只验证机制在真实 schema 上可用；外部效度看第 5 节 BIRD。free-query 没有断言与模板兜底，离线会如实降级为空结论。

## 7. 规划层评测（44 题，三套规划器配对）

规划是报告入口：技能漏了，下游数据再准也缺维度；技能多了，白跑子 agent、稀释结论。真值：金标准 36 题的人工 `dims` + 8 条压力题；期望集 = `dims ∪ {overview}`（规划器契约强制补 overview），exact = 技能集合完全一致（`eval/planner_bench.py`）。

| 规划器 | exact | micro P/R/F1 | 多规划 / 漏规划 |
| --- | --- | --- | --- |
| 关键词规则（离线兜底） | 33/44 = 75.0%（Wilson [60.6, 85.4]） | 0.895 / 1.000 / 0.945 | 11 / 0 |
| LLM（现网提示） | 36/44 = 81.8%（Wilson [68.0, 90.5]） | 0.839 / 1.000 / 0.913 | 8 / 0 |
| LLM + 最小化约束（消融） | **40/44 = 90.9%**（Wilson [78.8, 96.4]） | 0.989 / 0.968 / 0.978 | 1 / 3 |

配对 McNemar（exact）：关键词→LLM **p=0.5488**（+6.8pt）；关键词→最小化 p=0.0923（+15.9pt）；LLM→最小化 p=0.125（+9.1pt，仅 4 条净改对）。三组均未过 0.05——方向一致但样本不足，不能宣称提示修复有效。

发现：两套现网规划器 44/44 零漏规划，失误全是多规划（关键词被「营收」误触发趋势 11 题；LLM 对含糊问题一次拆全四维 8 题）。最小化提示把多规划压到 1 题，代价是 3 条含糊题漏掉趋势维度；**变体未上线**——改线上提示需重录金标准并复评报告质量。

成本：三模式一次 88 次调用、44,098+4,176 token、$0.0073、70.5s（deepseek-chat，温度 0，2026-12-11）；契约合法 44/44。工件：`eval/runs/planner_per_case_20261211.csv`、`eval/runs/planner_20261211.log`。复现：`python -m eval.planner_bench [--llm|--prompt-fix]`。

## 8. 工具协议 A/B（Day 8-9）

同一 ReAct 循环、同一任务集（金标准 `dims` 展开的 40 个非 overview 子任务）、同一租户工具，只换动作表达：JSON 文本动作 vs 原生 function calling。主指标「最终数据正确」按金标准真值逐维度比对（`run_eval.check_item`），不是结果不变量自洽；修复闭环两臂共用（deepseek-chat，温度 0，单次运行，2026-12-11）。

| 指标 | JSON 文本动作（现网） | 原生 function calling |
| --- | --- | --- |
| 最终数据正确 | **39/40 = 97.5%**（Wilson [87.1, 99.6]） | 36/40 = 90.0%（Wilson [76.9, 96.0]） |
| 首轮无修复 | 16/40 | 11/40 |
| 协议合法 | 166/167 动作可解析（1 条未解析） | **226/226 tool_call（0 未解析）** |
| 平均步数（未修复任务） | 3.00（23 题） | 4.06（18 题） |
| 触发修复/兜底 | 17 | 22 |
| LLM 调用 | 184 | 248 |
| token（入+出） | 279,581 + 45,308 | 498,324 + 72,988 |
| 成本 / 耗时 | $0.0518 / 298.3s | $0.0902 / 401.7s |

配对 McNemar（精确双侧）：最终数据正确 b=3 / c=0，**p=0.25**；首轮无修复 b=6 / c=1，p=0.125。均未达显著。

结论：原生协议合法性 100%，但正确率没有提升（方向反而不利，3 条区域题 JSON 对/原生错），成本 +74%、墙钟 +35%、平均步数更多；**不改变现网默认**，`NativeToolPolicy` 保留为消融臂。失败里有 2 条是「行集合与数值都对、但没有排序，首位不是 Top1」——走过修复闭环并记为 `repaired`，因为不变量校验只查守恒/覆盖，查不出排序语义；另有 2 条区域/品类被问成 16 行交叉表（其中 1 条 JSON 也错）。

复现：`python -m eval.protocol_bench`（逐题进度 + 检查点续跑；`--limit 6` 冒烟）。工件：`eval/runs/protocol_per_task_20261211.csv`、`eval/runs/protocol_20261211.log`，明细 `reports/protocol_bench.json`。

## 9. 工程化质量门禁（Day 10）

```bash
pip install -r requirements-dev.txt
ruff check .                        # 0 error
mypy                                # 生产范围 48 模块 0 error
pytest --cov --cov-report=term      # 67 项；覆盖率 23.38%（门槛 22%）
```

- lint：ruff 显式 `select = ["E4","E7","E9","F","I","W"]`，120 列；首轮 143 个问题 → 自动修 72、手工修 10、62 条 E402 经评估用 per-file-ignores 放行（selftest/scripts/eval 必须先设环境再导入；两个 CLI 先 reconfigure stdout），最终 0 error。不启用 BLE/S110——吞异常在降级路径里是有意设计。
- 类型：mypy 门禁锁定生产 48 模块（`--exclude '(selftest)'`、`--explicit-package-bases`），修复 21 个真实类型问题（类内 `def list` 遮蔽内置类型导致返回注解失效 → `builtins.list`；缺注解；`sys.stdout.reconfigure` 探测；重试循环缺兜底 raise）。eval/selftest 刻意使用假对象与动态属性，不纳入类型门禁。
- 单测：`tests/` 12 个文件、67 项离线用例，覆盖 ReAct 循环与两种协议策略（含 tool 角色回灌）、规划归一化/关键词回退、结果不变量、技能加载、协议分类器、McNemar/Wilson、脱敏、HITL、OTel、语义层分流。
- 覆盖率：生产包实测 23.38%，`fail_under = 22`；omit 包内 selftest 脚本。低数字是口径选择：SQL 执行、PG/S3 适配器、API 链路等集成路径由 20+ 个 selftest、评测与回放 job 覆盖，不用集成测试凑覆盖率。
- 技能清理：补齐 `skills/overview` 与 `skills/region-analysis` 的 SKILL.md，四个技能正文统一 `status='completed'` 口径。
- CI：新增独立 `quality` job（ruff → mypy → pytest --cov），与自测、回放、PG、镜像 job 并列。

## 10. 已知边界

- 回放只验证「录制时的真实产出」能通过逐维度断言；规则 rubric 是机制性满分，不等于在线裁判分。
- 在线数字依赖模型与温度：未固定温度时同一份代码跑出过 34/36 与 36/36。
- 24 条变异覆盖 7 类错误族，全部检出，但 Wilson 95% 下界只有 86.2%；它证明机制覆盖，不是「准确率 100%」。修复层 19/24，说明检出与修复是两种能力。
- BIRD 需要自行下载数据集并消耗 API 预算；仓库不包含数据集。
- Chinook 案例只有 3 题、由作者出题，是链路冒烟而非外部效度；free-query 无断言/无模板兜底，正确性依赖在线模型与外部复核。
- 规划评测 44 题、单次运行（温度 0）；exact 依赖期望策略（含糊题默认 overview+trend 是一种标注选择）；最小化提示是消融，未改线上规划器。
- 工具协议 A/B 为单次运行（温度 0）、40 题配对；「最终数据正确」采用金标准维度断言，含排序/首位约定；修复层的不变量校验不覆盖排序语义，`repaired` 不等于真值正确。
- 单元测试覆盖率为 23.38%，只统计 pytest 直接覆盖的纯逻辑；集成路径依赖 selftest 脚本与评测回放，二者口径不可互换。
- 补齐 overview/region-analysis 的 SKILL.md 后，在线探查的区域题 guide 会多注入一份口径正文；该变更未重跑协议 A/B（A/B 的结论对象是动作协议，不是提示词内容）。

## 11. 变更记录

- 2026-12-11：新增 `eval/recordings/llm.json` 录制；`record_golden` 的 meta 记录温度/耗时/token/延迟/成本；`.env.example` 固定温度 0。
- 2026-12-11（Day 2）：温度 0 连跑 3 次在线评测并归档日志（`eval/runs/`）；CI 增加无 Key 的 llm.json 回放 job；`telemetry.usage_summary()` 统一输出 LLM 用量。
- 2026-12-11（Day 3-4）：语义变异集 8 → 24 条（7 类错误族），正确对照 4 → 12 条；检出与误报附 Wilson 95% 区间；在线修复层重测 19/24 vs 盲改 6/24。
- 2026-12-11（Day 5）：BIRD 逐题工件 CSV + 配对 McNemar 检验（`eval/bird_mcnemar.py`、`eval/fixtures/bird_mini_*.json`）；验证器 vs 同批投票 p=0.0054（显著），语义块净 +3.0pt p=0.146（未达显著）；`bird_bench --mini` 固定 10 题冒烟子集。
- 2026-12-11（Day 6）：Chinook 真实数据案例（`scripts/chinook_case.py`）：外部库 free-query 端到端 3/3 经独立参考 SQL 复核（工件 `eval/runs/chinook_case_20261211.md`）；修 free-query 结论为字典原样输出的问题；`/data/chinook/` 加入 `.gitignore`。
- 2026-12-11（Day 7）：规划层评测（`eval/planner_bench.py`）：44 题三模式配对（关键词 33/44、LLM 36/44、最小化提示 40/44），三组 McNemar 均未达显著；定位「零漏规划、失误全是多规划」，最小化提示以 3 条漏规划换 1 条多规划，未上线；逐题 CSV + 日志入库。
- 2026-12-11（Day 8-9）：工具协议 A/B（`eval/protocol_bench.py`）：40 个子任务逐题配对，JSON 文本动作 39/40 vs 原生 function calling 36/40（McNemar p=0.25）；原生协议合法 226/226 但调用 +35%、token +78%、成本 +74%，未上线；逐题 CSV + 日志入库，检查点支持续跑。
- 2026-12-11（Day 10）：工程化质量门禁：`pyproject.toml` 增加 ruff/mypy/pytest/coverage 配置，`requirements-dev.txt` 锁版本；ruff 0 error、mypy 生产 48 模块 0 error；新增 `tests/` 12 文件 67 项离线单测，覆盖率 23.38%（门槛 22%）；补齐 `skills/overview`、`skills/region-analysis` 的 SKILL.md；CI 新增 `quality` job。另做一次在线回归（`eval/runs/run_eval_online_day10_20261211.log`）：金标准 36/36、检出 24/24 保持，LLM 裁判 4.31/5（33/36），对外口径更新为 4 次观测。
