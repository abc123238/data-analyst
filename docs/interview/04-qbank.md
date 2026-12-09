# 逐题追问资料

> 三章是叙述，这里是**追问库**：每问按「简短回答 + 源码细节」组织，用于练习面试官的连续追问。所有回答都以本仓库为准。

---

## 一、分层与编排

**Q：编排层能不能省掉？**
简短：不能，省掉就没地方统一推进流程和做故障隔离。
源码：`runtime/loop.py` 的 `run` 串起 规划→探查→HITL→汇总，并对每个子问题 `try/except` 实现单点失败隔离。

**Q：为什么 `on_event` 用回调？**
简短：让同一套流水线同时服务 CLI（不需要事件）和异步服务（SSE 要事件），流水线不必知道自己被谁观察。
源码：`loop.run(..., on_event=None)`，默认 no-op；`api/jobs._execute` 传入「写 SQLite + 刷心跳」的回调。

**Q：运行时要 schema 有什么用？**
简短：`dataset_store.schema_summary(tenant_id)` 每次运行时读 `sqlite_master`（按租户过滤），所以上传的新表下一次分析自动可见。
源码：`tools/db.py::schema_summary`；`api/datasets.py` 建表后无需通知分析链。

---

## 二、循环与策略

**Q：`run_react` 为什么不 try 包住整个循环？**
简短：容错要分层。策略崩溃、未知工具、工具报错各有独立兜底，全包一层会分不清是哪类失败。
源码：`agents/react.py`——策略异常→`policy_error`；`tools.get` 为空→错误观察；执行异常→错误观察。

**Q：max_steps 设多少？怎么定？**
简短：默认 8；自纠错消融里按用例给不同步数做对照。
源码：`run_react(max_steps=8)`；`repair_bench` 基线 1 步、自纠错 `len(attempts)+1`。

**Q：`ScriptedPolicy` 和 `LLMPolicy` 接口一致吗？**
简短：一致，都实现 `next(task, history) -> action`，所以同一循环能换大脑。
源码：`agents/react.py` 两个类；`explorer.investigate` 按在线/离线选用。

**Q：模型输出不是合法 JSON 怎么办？**
简短：`extract_json` 用 `JSONDecoder.raw_decode` 从每个 `{`/`[` 起点试解析第一个完整结构；抽不到就收尾、走降级。
源码：`agents/react.py::extract_json`、`LLMPolicy.next`。

---

## 三、规划与技能

**Q：模型给了一个不存在的技能怎么办？**
简短：`normalize` 白名单过滤掉，非法项直接丢弃。
源码：`agents/planner.py::_normalize`，`_VALID` 限定四个技能。

**Q：为什么强制第一个是 overview？**
简短：报告需要一个全局概览做开头，且它是其它维度的分母来源。
源码：`_normalize` 若无 overview 则插入；`reporter.compose` 从 overview 取营收/订单/客单价。

**Q：渐进加载到底省了什么？**
简短：规划阶段只读 name/description，省掉把全文塞进规划上下文的开销。
源码：`skills/loader.py::list_skills` vs `load`；`loop.run` 里 `loader.load` 在探查前才调。

---

## 四、隔离与自纠错

**Q：隔离后子 agent 看不到全局，会不会算错？**
简短：不会，因为每个技能自带了口径 + 标准 SQL，等于把「这一摊怎么算」打包给了它。
源码：`skills/*/SKILL.md` 的口径/标准 SQL/解读要点；`explorer.investigate` 注入 `guide=skill.body`。

**Q：自纠错的观察会不会越积越多？**
简短：会，所以回灌前 `_shrink` 把 rows 截到 20 行并注明。
源码：`agents/react.py::_shrink`，在 `LLMPolicy.next` 拼历史时调用。

**Q：取数据用「最后一次成功」还是「第一次成功」？为什么？**
简短：最后一次成功。这样多步修正后拿到的是最终正确结果；全失败则保留最后错误。
源码：`agents/explorer.py::_extract` 遍历全部 step 取最后状态。

**Q：原来那个 91.9% 的自纠错，为什么不能用了？**
简短：`attempts` 是作者预写的 SQL 序列，8.1% 与 91.9% 都是构造值，只验证循环能重试、能终止。真实模型下拼写级故障给不给报错都是 96.8%（无区分度），语义级故障盲改 3/6、给提示 5/6——所以诊断必须外部化。
源码：`eval/repair_bench.py`（构造值，仅作循环测试）、`eval/selfcheck_bench.py`（真实度量）、`agents/verify.py`（结果不变量）。

---

## 五、工具与安全

**Q：只读 SQL 只靠关键词黑名单吗？**
简短：不是，关键词只是早失败；硬边界是 `mode=ro` 只读连接 + 连接级 authorizer + 限行。
源码：`tools/db.py::classify`（词法）、`query`（`file:...?mode=ro` + `fetchmany(limit)`）。

**Q：沙箱默认安全吗？**
简短：demo 的进程级只是可用性兜底，不算安全沙箱；企业模式已强制 docker/e2b 硬依赖，缺则 fail-closed。
源码：`sandbox/executor.py::run_python`（demo 自动降级，`_require_isolation()` 下拒绝降级）；`backend_info` 报告可用性。

**Q：环境变量白名单为什么重要？**
简短：防止 API Key 等敏感变量被带进被执行代码里泄漏。
源码：`sandbox/_run_process` 的 `env` 只放 PATH/SystemRoot/TEMP/PYTHONIOENCODING 等。

**Q：上传文件的列名保留中文又不注入，怎么做到？**
简短：用双引号标识符，内部 `"`→`""` 转义。
源码：`api/datasets.py::_q`、`ingest`（表名白名单 + 内置表保护 + 体积/行数上限）。

---

## 六、可靠性与可观测

**Q：LLM 最终失败为什么不抛异常？**
简短：「模型不可用」是预期状态，返回 None 让调用方一句降级即可，免层层 try。
源码：`llm/client.py::chat` 吞异常返回 None；`explorer` 据此回退模板。

**Q：重试退避怎么算？**
简短：只对 429/5xx/网络错误重试，`min(0.5*2^i, 4)`，0.5/1/2/4 秒封顶；有 `Retry-After` 按它等；4xx 直接失败。
源码：`llm/client.py::_call`。

**Q：调用树是怎么自动出来的？**
简短：span 用栈维护 parent_id，`with span` 嵌套即树。
源码：`telemetry/otel.py::span/_start/_end`。

**Q：成本为什么离线是 0？**
简短：成本依赖模型返回的 usage，没有真实调用就没有 usage，如实为 0。
源码：`otel.record_llm`（读 usage）；`gate.evaluate` 离线对延迟/成本 SKIP。

---

## 七、评测与生产化

**Q：金标准真值为什么不从报告里取？**
简短：那样等于自己证明自己；真值必须独立直连 SQL 算。
源码：`eval/run_eval.py::_truth`。

**Q：门禁为什么抽成纯函数？**
简短：为了单测。纯函数注入合成指标就能覆盖通过/失败/SKIP。
源码：`eval/gate.py::evaluate`；`eval/selftest_gate.py` 五个分支。

**Q：SSE 怎么保证不漏最后一帧？**
简短：先落 done 事件、再置终态；SSE 读事件后看状态，顺序上不会提前收尾。
源码：`api/jobs.py::_execute` 的顺序；`api/app.py::job_events` 的 `events_since` 回放+跟随。

**Q：多 worker 怎么不抢同一条任务？**
简短：`BEGIN IMMEDIATE` 拿写锁，事务内查+改状态。
源码：`api/jobs.py::claim_next`。

**Q：worker 崩了任务怎么办？**
简短：心跳超时被 `requeue_stale` 回收重跑；启动时和每 30s 各一次。
源码：`api/jobs.py::requeue_stale`；`workers/runner.py::main`。

**Q：这套能直接上大流量生产吗？**
简短：不能直接上大流量。demo 是单 SQLite + 可选 Bearer；企业模式已切 Postgres/S3、RBAC + 租户隔离，但仍无分布式队列、多区域与断点续跑——适合内网/中等负载，扩展方向见限制一章。
源码：`api/jobs.py`（单文件队列）、`api/app.py::_auth`（简单 Bearer）、`10-limitations.md`。
