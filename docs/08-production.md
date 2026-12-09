# 生产化：HTTP、异步任务与队列

> **本文目标：** 讲清系统如何从「一个 CLI」变成「一个能对外服务、能异步、能横向扩展、能崩溃恢复」的系统。代码摘要用伪代码 + 注释。

CLI 能演示，但线上需要三样东西：**一个不阻塞的接口**、**一个能扛住并发的执行模型**、**一个坏了自己能恢复的机制**。本章逐层展开。

---

## 一、三个层次

```text
① HTTP 同步   POST /analyze        一次请求 → 一次报告（简单，但会阻塞）
② 异步任务    POST /analyze/async  提交即返 job_id；进度落库；SSE 订阅
③ 队列模式    TASK_MODE=queue      API 只入队；独立 worker 领取执行；可多开横向扩展
```

② 是 ① 的生产替代：长任务不应该占住请求线程。③ 是 ② 的扩展：把「谁来执行」从 API 进程里拆出去。

---

## 二、HTTP 服务层

`api/app.py` 暴露一组接口，纯逻辑抽在 `api/service.py`（不依赖 FastAPI，便于单测）。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/` | 托管 Web 前端（单文件） |
| GET | `/health` | 状态 + 沙箱后端 + 任务模式 |
| POST | `/analyze` | 同步分析，返回报告 + 图表 + 指标 |
| POST | `/analyze/async` | **202** + `{job_id, status:"queued"}` |
| GET | `/jobs` | 历史运行列表（SQLite/Postgres 持久化，按租户过滤） |
| GET | `/jobs/{id}` | 任务状态 + 结果摘要 + 事件数 |
| GET | `/jobs/{id}/events` | **SSE** 流式进度（`?ticket=` 短时票据） |
| POST | `/jobs/{id}/ticket` | 签发 60s SSE ticket（Bearer 鉴权） |
| POST / GET | `/datasets` | CSV/Excel/TSV/JSON 上传建表（multipart）/ 列出表 |
| GET | `/reports/{name}` | 取报告或图表（含路径穿越校验） |

### 2.1 鉴权：demo 兼容，企业模式 RBAC

```python
# api/deps.py -> get_principal（伪代码）
def get_principal(authorization):
    s = load_settings()
    token = bearer(authorization)
    if s.auth_mode != "enforce":          # demo：API_KEY 兼容 / 无 Token 返回 demo 管理员
        if env.API_KEY and token != env.API_KEY: raise 401
        return principal_from(verify_token(token)) or demo_principal()
    info = verify_token(token)            # 企业：必须有效 Token
    if not info: raise 401
    p = principal_from(info)              # user_id / tenant_id / role
    if not can(p, action): raise 403      # RBAC：admin / analyst / viewer
    return p
```

SSE 有单独的解析路径 `resolve_sse()`：`EventSource` **不能带自定义 header**，所以优先用 `/jobs/{id}/ticket` 签发的**短时 ticket**（`?ticket=`，默认 60s），避免把长效 Token 放进 URL；demo 仍兼容 `?token=`/`API_KEY`。

### 2.2 路径穿越校验

```python
@app.get("/reports/{name}")
def report(name):
    if pathlib.Path(name).name != name:    # 只允许纯文件名，挡掉 ../ 之类
        raise 400
    ...
```

`/reports/{name}` 直接读文件系统，必须防止 `name` 里夹带 `../`。

---

## 三、异步任务：提交即返 + 事件落库 + SSE

### 3.1 存储结构

任务与事件落在 `data/jobs.db`，`PRAGMA journal_mode=WAL`（读写并发更友好）：

```sql
jobs(id PK, question, status, created_at, started_at, finished_at,
     mode, report_path, metrics, result, error, attempts)
job_events(job_id, seq, ts, type, data, PRIMARY KEY(job_id, seq))
```

`mode` / `worker_id` / `heartbeat_at` / `auto_approve` / `attempts` 等列会在老库上自动补齐（启动时检查 `PRAGMA table_info`）。

### 3.2 提交与执行

```python
# api/jobs.py（伪代码）
def submit(question, auto_approve):
    job_id = store.create(question)        # 状态 queued
    mode = TASK_MODE()                     # inline | queue
    if mode == "inline":
        executor.submit(_execute, store, job_id, ...)   # 进程内线程池后台跑
    return {"job_id": job_id, "status": "queued", "mode": mode}

def _execute(store, job_id, question, auto):
    seq = store.max_seq(job_id)
    def on_event(evt):
        seq += 1
        store.append_event(job_id, seq, evt)   # 事件先落库
        store.heartbeat(job_id)                # 顺带心跳
    try:
        store.set_running(job_id)
        on_event({"type": "start", ...})
        summary = service.analyze(question, on_event=on_event)   # 传回调
        on_event({"type": "done", ...})                            # 终事件先落库
        store.finish(job_id, "succeeded", result=summary)          # 再置终态
    except Exception as e:
        on_event({"type": "failed", "error": str(e)})
        store.finish(job_id, "failed", error=str(e))
```

### 3.3 一个关键顺序：先事件、后终态

`on_event({"type":"done"})` 在 `store.finish(...)` **之前**。原因是 SSE 的消费逻辑是「读事件，再看任务状态」：如果先把状态置为终态、再写 done 事件，SSE 有可能在两者之间读到「已是终态但 done 事件还没落库」，于是提前收尾、漏掉最后一条事件。**先落终事件、再置终态**，从顺序上杜绝漏尾。

### 3.4 SSE：先回放、再跟随

```python
# api/app.py -> job_events（伪代码）
async def gen():
    cursor = 0
    while not timeout:
        evs = await run_in_threadpool(store.events_since, job_id, cursor)  # 阻塞 IO 进线程池
        for e in evs:
            cursor = e.seq
            yield f"event: {e.type}\ndata: {json}\n\n"
        job = await run_in_threadpool(store.get, job_id)
        if job and job.status in TERMINAL and not evs:  # 终态且已无新事件 → 收尾
            yield "event: end ..."; return
        await asyncio.sleep(0.2)                        # 异步等待，不占线程
```

`events_since(job_id, cursor)` 让 SSE 既能**回放**订阅前已产生的事件（`cursor` 初始为 0），也能**跟随**订阅后新产生的事件。这正是「先回放、再跟随到终态」的实现。

### 3.5 每任务计量：任务作用域

`service.analyze` 用 `with otel.run_scope() as acc:` 包住 `loop.run`，期间产生的 token/成本/span 都累加到该任务自己的账本里，并发任务互不干扰（见 [可观测性](./06-observability.md) 第五节）。没有它，异步任务会读到进程累计值。

---

## 四、队列模式：SQLite 当队列 + 崩溃恢复

`TASK_MODE=queue` 时，API **只入队**，由独立 worker 进程消费。

### 4.1 原子领取

多 worker 并发时，绝不能抢到同一条。`claim_next` 用 `BEGIN IMMEDIATE` 拿写锁：

```python
# api/jobs.py -> claim_next（伪代码）
def claim_next(worker_id):
    c.execute("BEGIN IMMEDIATE")                 # 立即拿写锁，别的 worker 阻塞等待
    row = SELECT ... WHERE status='queued' ORDER BY created_at LIMIT 1
    if not row: c.execute("ROLLBACK"); return None
    UPDATE jobs SET status='running', worker_id=?, heartbeat_at=? WHERE id=? AND status='queued'
    c.execute("COMMIT")                          # 提交后别的 worker 才能领下一条
    return {id, question, auto_approve}
```

`BEGIN IMMEDIATE` + 事务内「查 + 改状态」，保证同一条任务只会被一个 worker 领走。企业模式（`JOBS_BACKEND=postgres`）语义等价，改用 `SELECT ... FOR UPDATE SKIP LOCKED` 领取，不再受单文件写锁限制。

### 4.2 崩溃恢复：心跳 + 回收

worker 每执行一步都会刷 `heartbeat_at`（`on_event` 里顺带调用）。如果它中途崩溃，心跳就停在某个时刻。

`requeue_stale` 把「running 且心跳超时」的任务重置回 `queued`，让别的 worker 重跑：

```python
# api/jobs.py -> requeue_stale（伪代码）
def requeue_stale(older_than_sec=120, max_attempts=3):
    UPDATE jobs SET status='failed', error='心跳超时且超过最大重试次数'
    WHERE status='running' AND 心跳超时 AND COALESCE(attempts,0) >= max_attempts   # 先判死
    UPDATE jobs SET status='queued', worker_id=NULL, heartbeat_at=NULL
    WHERE status='running' AND 心跳超时 AND COALESCE(attempts,0) < max_attempts    # 再回收
```

worker 在**启动时**和**每 30 秒**各调一次回收，所以「一个 worker 挂了，它的任务会被别的 worker 接手重跑」，不会永久卡死；`claim_next` 每次领取把 `attempts` 加 1，同一任务重跑超过 3 次直接判失败，避免「一崩溃就无限重跑」。执行期间另有独立心跳线程每 15 秒续一次，长 LLM 调用不会因为中间没有事件被误判卡死。

### 4.3 worker 主循环

```python
# workers/runner.py -> main（伪代码）
worker_id = f"w-{pid}"
requeue_stale(stale)                  # 启动先回收一波
while True:
    if now - last_reap > 30:
        requeue_stale(stale); last_reap = now   # 周期性回收
    jid = process_one(store, worker_id)         # 领一条并执行
    if not jid: sleep(poll)                     # 没任务就轮询等待
```

多开几个 `python -m workers.runner` 即可横向扩展：demo 下共享同一个 SQLite 文件、靠 `BEGIN IMMEDIATE` 协调；企业模式下共享 Postgres，靠行锁协调。

### 4.4 inline vs queue 对照

| 维度 | inline（默认） | queue |
| --- | --- | --- |
| 谁执行 | API 进程内线程池 | 独立 worker 进程 |
| 横向扩展 | 受单进程限制 | 多开 worker 即可 |
| 崩溃影响 | 进程挂则任务丢 | 心跳回收后重跑 |
| 适用 | 演示、单机 | 多 worker 部署 |

---

## 五、容器与 CI

- **Dockerfile**：`python:3.12-slim`，非 root 用户运行，`HEALTHCHECK` 探 `/health`，`CMD` 用 uvicorn 起服务。
- **docker-compose**：`api`（:8000）+ 可选 `jaeger`（:16686 UI / :4317 OTLP）；`--profile enterprise` 另起 `postgres` + `minio`（S3 兼容）。
- **CI（`.github/workflows/ci.yml`）**：安装 API 依赖后，依次跑 **18 个自测 + `eval.latency_bench` / `eval.run_eval` / `eval.gate`**；另设 Postgres service job 跑存储适配器与多租户隔离；再单独 job 构建镜像。

```text
CI 顺序：
  容错/自纠错/指标/沙箱 自测
  同步API/异步任务/前端/数据接入/队列 自测
  身份/脱敏/审计/治理/模式/隔离 + 存储适配器 自测
  门禁逻辑单测 → latency_bench → run_eval（金标准+消融+质量）→ gate（阈值断言）
  Postgres service job：存储适配器 + 多租户隔离
  docker build
```

任一步非零退出，流水线变红。

---

## 六、取舍与练习

**反例。** 假设异步任务用内存字典存状态。API 一重启，历史全丢；SSE 回放无从谈起；多 worker 也无法共享。落 SQLite(WAL) 换来了「重启可回看、跨进程共享」——代价是写并发受单文件限制，这是为演示/中等负载做的取舍。

**练习一：跑一次完整异步链。** `python -m api.selftest_jobs`，对照它断言的五个事件（planned / subagent_start / subagent_done / report / done）。

**练习二：模拟崩溃恢复。** `python -m workers.selftest_queue`，重点看第二项：把 running 任务心跳改成很久以前，`requeue_stale` 应把它回收为 queued。

> **指标回指。** 队列与异步的正确性由自测保证，性能/成本回退由 [评测体系](./07-evaluation.md) 的 CI 门禁把关。

---

**本篇涉及的源码：** `api/app.py`、`api/service.py`、`api/jobs.py`、`workers/runner.py`、`Dockerfile`、`docker-compose.yml`、`.github/workflows/ci.yml`。
