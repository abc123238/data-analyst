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

2026-12-11 首跑（当时 `.env` 未固定温度，实际温度 0.2）：

| 项 | 结果 |
| --- | --- |
| 金标准 | 36/36（留出 6/6） |
| 语义错检出 | 8/8（正确查询误报 0/4） |
| LLM 裁判 | **4.42/5**，≥4 分 **35/36**（1 份 robustness 题 3/5） |
| 总评 | FAIL（唯一未达标项是这份 3/5 的软质量问题） |

同日固定温度 0 后的录制回放见第 2 节。温度 0 下的三次在线裁判复跑（Day 2）将补充到本节；在此之前，对外口径写「**约 4.4/5，35–36/36 ≥4 分**」，不要写死 36/36。

## 4. 外部基准（BIRD Mini-Dev）

见 [docs/07-evaluation.md](docs/07-evaluation.md) 第六节（2026-12-10，deepseek-chat，temperature=0）：

- 单轮基线 EX **41.4%**（207/500）
- 官方列描述语义块 **45.0%**（同模板对照 42.0%，净 +3.0pt）
- 语义块 + 4 候选 + 验证器 **51.8%**（同批多数投票 48.0%，净 +3.8pt）

数据集 800MB 不入库，按 docs/07 下载后运行：

```bash
python -m eval.bird_bench --gold              # 评测器自检，应 500/500
python -m eval.bird_bench --all --workers 8   # 单轮基线
```

## 5. 已知边界

- 回放只验证「录制时的真实产出」能通过逐维度断言；规则 rubric 是机制性满分，不等于在线裁判分。
- 在线数字依赖模型与温度：未固定温度时同一份代码跑出过 34/36 与 36/36。
- BIRD 需要自行下载数据集并消耗 API 预算；仓库不包含数据集。

## 6. 变更记录

- 2026-12-11：新增 `eval/recordings/llm.json` 录制；`record_golden` 的 meta 记录温度/耗时/token/延迟/成本；`.env.example` 固定温度 0。
