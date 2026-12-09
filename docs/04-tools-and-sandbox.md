# 工具层与可插拔沙箱

> **本文目标：** 讲清智能体能调用的工具如何被收敛、如何保证只读、不可信代码在哪里执行，以及安全边界画在哪。代码摘要用伪代码 + 注释。

智能体的「手」就是工具。工具设计得好不好，决定了两件事：模型能不能少出错，以及出错了会不会闯祸。

---

## 一、工具层的三条原则

工具层在 `tools/`，由 `agents/toolkit.py` 注册。它守三条原则：

1. **统一返回 `{ok, ...}`**：无论成功失败，都返回一个带 `ok` 字段的字典，让循环能无差别地把结果当观察回灌。
2. **只读优先**：SQL 工具强制只读连接 + 危险语句黑名单。
3. **执行可插拔**：Python 代码不在主进程里跑，而是丢给可插拔沙箱。

---

## 二、工具注册表

子 agent 能用的工具只有三个，在 `agents/toolkit.py` 里注册并包了 span 与指标：

```python
# agents/toolkit.py（伪代码）
def list_schema():
    with span("tool.list_schema"):
        incr("tool_calls_total", tool="list_schema", ok=True)
        return {"ok": True, "schema": db.schema_summary(tenant_id)}   # 按租户可见的精简表结构

def run_sql(sql, limit=500):
    with span("tool.run_sql"):
        try:
            r = db.query(sql, limit=limit)                      # 只读 + 限行
            incr("tool_calls_total", tool="run_sql", ok=True)
            return {"ok": True, "columns": r.columns, "rows": r.rows, "row_count": r.row_count}
        except PermissionError as e:                            # 命中危险语句
            incr("tool_calls_total", tool="run_sql", ok=False)
            return {"ok": False, "error": str(e), "dangerous": True}
        except Exception as e:                                  # 语法/列名等执行错误
            incr("tool_calls_total", tool="run_sql", ok=False)
            return {"ok": False, "error": f"SQL 执行错误：{e}"}

def run_python(code):
    return sandbox.run_python(code)                             # 丢给沙箱
```

注意 `run_sql` 把 `PermissionError` 单独接住：它来自「危险语句被拒」，会带一个 `dangerous=True` 标记。这不是为了崩溃，而是让模型知道「你写的是写操作，换只读的」。

---

## 三、只读 SQL：三道闸

`tools/db.py` 用三道闸保护数据库：

```python
# tools/db.py（伪代码）
READONLY_OK = ("select", "with")
DANGEROUS = re.compile(r"\b(insert|update|delete|drop|alter|attach|detach|"
                       r"pragma|create|vacuum|truncate)\b|\breplace\s+into\b")
STRIP = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|`[^`]*`|--[^\n]*|/\*.*?\*/", re.S)

def classify(sql):
    s = STRIP.sub(" ", sql).strip().lower()     # 闸一：先剥离字符串/引号标识符/注释
    if not s.startswith(READONLY_OK) or DANGEROUS.search(s):
        return "dangerous"                      # 再按单词边界匹配危险词
    return "safe"

def query(sql, limit=500):
    if classify(sql) != "safe":
        raise PermissionError("仅允许只读查询")  # 闸二：不安全就抛，由工具层转成观察
    uri = f"file:{config.analytics_path()}?mode=ro"   # 闸三：以只读方式打开数据库（路径动态取）
    con = sqlite3.connect(uri, uri=True)
    con.set_authorizer(_authorizer)             # 闸三续：连接级硬拒 INSERT/UPDATE/DELETE…
    cur = con.execute(sql)
    rows = cur.fetchmany(limit)                 # 闸三续：最多取 limit 行，防全表拖库
    ...
```

三道闸叠加，效果是：即便模型写出 `DELETE FROM orders`，也会在 `classify` 处被拒；即便绕过了词法检查，`mode=ro` 的连接和连接级 `authorizer` 也让写入无法落库；即便查了一张大表，`fetchmany(limit)` 也限制返回量。

### 3.1 词法拦截的边界

`classify` 是**词法层面**的判断：先剥掉字符串、引号标识符和注释，再看开头、按单词边界查危险词。所以 `replace()` 函数、`status='deleted'`、`created_at` 列名都不会被误杀，而 `REPLACE INTO`、`DELETE` 会。它不是 SQL 解析器，不应被宣传成数学意义上的完备；真正兜底的是「只读连接 + 连接级 authorizer」这道硬边界：数据库层面根本不允许写。

> 词法拦截是为了**早失败、给模型清晰反馈**；只读连接才是**不可绕过的硬约束**。

---

## 四、可插拔沙箱

模型的 `run_python` 会执行不可信代码，所以绝不能在主进程里 `exec`。`sandbox/executor.py` 提供三种后端，按 `SANDBOX_BACKEND` 选择：

| 后端 | 隔离级别 | 依赖 | 关键参数 |
| --- | --- | --- | --- |
| `process`（默认） | 进程级 | 无 | 临时目录（用后即删）+ 环境变量白名单 + 超时硬杀 |
| `docker` | 容器级 | 本机 Docker | `--network=none --memory 256m --cpus 1 --read-only --tmpfs` |
| `e2b` | 远程 VM 级 | E2B SDK + Key | 远程沙箱执行 |

**两种模式，策略不同：** demo（默认）可用性优先，docker/e2b 不可用时回退 `process`；企业模式（`ENTERPRISE_MODE=1`）只允许 `docker/e2b`，启动和运行都拒绝 `process`，缺强隔离即 fail-closed。

### 4.1 统一的执行骨架

无论哪个后端，都遵循「准备 → 执行 → 收集产物」：

```python
# sandbox/executor.py（伪代码）
def run_python(code, inputs, timeout=15):
    if require_isolation() and resolved_backend() == "process":
        raise RuntimeError("强隔离不可用，拒绝降级")   # 企业模式 / REQUIRE_ISOLATION
    backend = env.get("SANDBOX_BACKEND", "process")
    if backend == "docker":
        return run_docker(...) if docker_available() else degrade_process(...)
    if backend == "e2b":
        try: return run_e2b(...)
        except:
            if require_isolation(): raise             # 强隔离：e2b 失败也不降级
            return degrade_process(...)               # demo：远程不可用 → 降级
    return run_process(...)                           # demo 默认：进程级

def run_process(code, inputs, timeout):
    work = tempfile.mkdtemp("sandbox_")             # 独立临时目录
    try:
        write(work/"main.py", code)
        if inputs: write(work/"input.json", json.dumps(inputs))
        env = {"PYTHONIOENCODING","SANDBOX","PYTHONDONTWRITEBYTECODE",
               "PATH","SystemRoot","TEMP","TMP"}     # 白名单：不带任何 API Key
        run([python, "main.py"], cwd=work, env=env, timeout=timeout)
        return {"ok": rc==0, "stdout":..., "stderr":..., "files": collect(work)}
    finally:
        shutil.rmtree(work, ignore_errors=True)     # 用完即删：长跑不再堆积临时目录
```

### 4.2 两种模式：demo 降级，企业 fail-closed

**demo（默认）：** `run_python` 里有两处降级——docker 不可用、e2b 执行失败，都退回 process。这不是「偷懒」，而是把**可用性放在隔离强度之前**：演示环境很可能没有 Docker，但分析链路不能因此停摆。代价是降级后的隔离强度变弱，所以系统会把 `degraded_from` 字段写进返回结果，让人知道「这次其实是进程级」；e2b 返回里带 `error` 时结果标 `ok=False`，不会把失败当成功。

**企业模式：** `_require_isolation()` 在 `ENTERPRISE_MODE=1` 或 `SANDBOX_REQUIRE_ISOLATION=1` 时为真。此时解析不到 docker/e2b 直接抛错，e2b 运行期失败也**不降级**；API 与 worker 启动时还会调 `assert_isolated(refresh=True)`，缺强隔离即拒绝启动。换句话说，**适配层仍可插拔，但策略层只允许强隔离后端**——`process` 只用于本地 demo，不是安全边界。

> 取舍：demo 保证面试现场/CI 开箱即跑；企业模式保证「不会以为开了隔离、实际没开」。两者不能同时默认，所以用显式的模式开关分开。

### 4.3 为什么用沙箱画图

`reporter.compose` 画图时不直接在主进程拼 SVG，而是把一段纯标准库的绘图代码丢进沙箱执行，读 `input.json`、写 `chart.svg`，再收集产物。

这么做的原因有二：**一是把「执行代码」统一收敛到沙箱一个出口**，而不是主进程里到处跑不可信代码；**二是零依赖**——沙箱里不装 matplotlib，用标准库字符串拼 SVG，保证开箱即跑。

---

## 五、MCP：把工具暴露成标准服务

`tools/mcp_servers.py` 把 db 和 py 两个工具集暴露为标准的 MCP server（可选，需 `pip install mcp`）：

```text
python -m tools.mcp_servers db   # 只读 SQL + schema，端口 8001
python -m tools.mcp_servers py   # 沙箱 Python 执行，端口 8002
```

没装 `mcp` 时它只打印提示、不报错，保证主流程不受影响。这一步的意义是**互操作性**：同一套工具既能被本项目的 agent 调用，也能被任何支持 MCP 的客户端复用。

---

## 六、安全边界画在哪

把散落在各处的边界收拢成一张表：

| 风险 | 边界 | 实现 |
| --- | --- | --- |
| SQL 写操作 | 词法黑名单 + 只读连接 + 限行 | `tools/db.py` |
| 不可信代码执行 | 沙箱（进程/容器/远程）+ 超时；企业模式强制 docker/e2b | `sandbox/executor.py` |
| 敏感环境变量泄漏 | 执行环境**白名单**，不带 Key | `sandbox/executor.py` |
| 上传数据文件的标识符注入 | 表名白名单 + 列名双引号转义 | `api/datasets.py` |
| 报告文件路径穿越 | `Path(name).name == name` 校验 | `api/app.py` |
| 对外接口越权 | Bearer/RBAC 鉴权 + 租户隔离（demo 可仅 `API_KEY`） | `api/deps.py`、`api/app.py` |

### 6.1 数据接入的标识符安全

上传数据文件时，表名和列名都来自用户，必须防注入。`api/datasets.py` 的做法：

```python
# api/datasets.py（伪代码）
_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")   # 表名严格白名单
PROTECTED = {"customers","products","orders","order_items"}  # 内置表禁止覆盖

def q(name):                       # 双引号标识符：保留中文，转义内部引号
    return '"' + name.replace('"', '""') + '"'

def ingest(table, filename, raw_bytes):
    if not _TABLE.match(table): raise ValueError("表名非法")
    if table in PROTECTED: raise ValueError("内置表禁止覆盖")
    n = next_version(tenant, table)          # 版本化：重复上传递增，不 DROP 旧数据
    CREATE TABLE data__<tenant>__<table>__v{n}(...)   # 物理表
    register(tenant, table, n)                        # dataset_versions
    CREATE OR REPLACE VIEW <table> AS SELECT * FROM ...  # 逻辑名指向最新版
    ...  # 解析各格式 → 列名经过 q() 再拼进 CREATE TABLE / INSERT
```

> 这一层的关键是「**永远不把用户输入直接拼进 SQL 标识符位**」——能白名单就白名单，必须用就用参数化或转义。

---

## 七、反例与练习

**反例。** 假设 `run_sql` 不校验、直接用可写连接。模型一旦写出 `DELETE FROM orders`（在自纠错里就有这种用例），数据就被删了，而且这条「危险写操作」在消融实验里恰好是一个故障注入用例——正是靠 `classify` 把它变成可修正的错误观察，系统才能安全地自纠错。

**练习一：看一次降级。** 在没装 Docker 的机器上设 `SANDBOX_BACKEND=docker`，跑 `python -m sandbox.selftest_backend`，观察返回里出现 `degraded_from`。

**练习二：看一次 fail-closed。** 设 `ENTERPRISE_MODE=1`、`SANDBOX_BACKEND=process`，跑 `python -c "from sandbox.executor import run_python; run_python('print(1)')"`，确认它抛「强隔离」错误而不是降级；再用 `python -m enterprise.selftest_mode` 覆盖启动期与运行期两条路径。

**练习二：越权尝试。** 用只读工具尝试 `DELETE FROM orders`，确认它返回 `ok:False, dangerous:True`，而不是真的删除。

> **指标回指。** 工具调用的成功/失败都被计入 `tool_calls_total{tool,ok}`，[评测体系](./07-evaluation.md) 的 CI 门禁会对「工具成功率 ≥ 0.99」做断言。

---

**本篇涉及的源码：** `agents/toolkit.py`、`tools/db.py`、`tools/pyexec.py`、`sandbox/executor.py`、`tools/mcp_servers.py`、`api/datasets.py`。
