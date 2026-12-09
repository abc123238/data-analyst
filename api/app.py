# FastAPI 服务层：把分析流水线暴露为 HTTP 接口。
# 启动：uvicorn api.app:app --host 0.0.0.0 --port 8000
# demo 默认 AUTH_MODE=off（仅 loopback 建议）；ENTERPRISE_MODE=1 强制身份/隔离/外部存储，缺失拒绝启动。
import asyncio
import time
import json
import uuid
import pathlib

from fastapi import (Depends, FastAPI, Header, HTTPException, Request, UploadFile,
                     File, Form)
from fastapi.responses import Response, StreamingResponse, HTMLResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

import config
from api import service, jobs, datasets
from api.deps import require_perm, resolve_sse, check_rate
from enterprise import audit, auth
from enterprise.quota import QuotaExceeded
from enterprise.rbac import Principal
from enterprise.settings import fail_fast, load_settings
from sandbox.executor import backend_info
from storage.factory import get_object_store
from storage.migrations import migrate_all


class AnalyzeReq(BaseModel):
    question: str
    auto_approve: bool = True


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _rid(request: Request) -> str:
    rid = getattr(request.state, "request_id", None)
    if not rid:
        rid = request.state.request_id = uuid.uuid4().hex[:12]
    return rid


def _tenant(request: Request) -> str | None:
    return getattr(request.state, "tenant_id", None)


def _inflight(store, tenant_id: str, limit: int = 200) -> int:
    return sum(1 for j in store.list(limit, tenant_id=tenant_id)
               if j["status"] in ("queued", "running"))


def create_app() -> FastAPI:
    s = fail_fast()                                   # 企业缺配置 → SystemExit（fail-closed）
    if s.migrate_on_start:
        migrate_all()
    if s.admin_user and s.admin_password:
        auth.bootstrap_admin(s.bootstrap_tenant, s.admin_user, s.admin_password,
                             role="admin")
    if s.enterprise:
        from sandbox.executor import assert_isolated
        try:
            assert_isolated(refresh=True)
        except RuntimeError as e:
            raise SystemExit(f"企业模式强隔离校验失败：{e}")

    app = FastAPI(title="企业数据分析 Multi-Agent", version="1.0.0")

    @app.middleware("http")
    async def _audit_mw(request: Request, call_next):
        rid = _rid(request)
        response = await call_next(request)
        path = request.url.path
        if path not in ("/", "/health"):
            audit.write("http.request", tenant_id=_tenant(request),
                        actor_id=getattr(request.state, "actor_id", None),
                        resource=path, result=str(response.status_code),
                        ip=_ip(request), request_id=rid, detail=request.method)
        return response

    @app.exception_handler(QuotaExceeded)
    async def _quota_handler(request: Request, exc: QuotaExceeded):
        return Response(content=json.dumps({"detail": str(exc)}, ensure_ascii=False),
                        status_code=429, media_type="application/json")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (config.ROOT / "web" / "index.html").read_text(encoding="utf-8")

    @app.get("/health")
    def health():
        info = backend_info()
        st = load_settings()
        return {"status": "ok", "sandbox": info["sandbox_backend"],
                "docker_available": info["docker_available"],
                "e2b_available": info["e2b_available"],
                "task_mode": jobs.TASK_MODE(),
                "mode": "enterprise" if st.enterprise else "demo",
                "auth": st.auth_mode,
                "storage": {"jobs": st.jobs_backend, "analytics": st.analytics_backend,
                            "objects": st.object_store},
                "isolation_required": st.enterprise}

    @app.post("/analyze")
    def analyze(req: AnalyzeReq, request: Request,
                p: Principal = Depends(require_perm("analyze"))):
        request.state.tenant_id, request.state.actor_id = p.tenant_id, p.user_id
        if not req.question.strip():
            raise HTTPException(status_code=400, detail="question 不能为空")
        check_rate(p.tenant_id)
        audit.write("analyze", tenant_id=p.tenant_id, actor_id=p.user_id,
                    resource="pipeline", result="start", ip=_ip(request),
                    request_id=_rid(request), detail={"qlen": len(req.question)})
        return service.analyze(req.question, req.auto_approve,
                               tenant_id=p.tenant_id, owner_id=p.user_id)

    # ---------------- 异步任务：提交即返回，进度可轮询/SSE 订阅 ----------------

    @app.post("/analyze/async", status_code=202)
    def analyze_async(req: AnalyzeReq, request: Request,
                      p: Principal = Depends(require_perm("analyze"))):
        request.state.tenant_id, request.state.actor_id = p.tenant_id, p.user_id
        if not req.question.strip():
            raise HTTPException(status_code=400, detail="question 不能为空")
        check_rate(p.tenant_id)
        st = load_settings()
        store = jobs.get_store()
        if st.max_jobs > 0 and _inflight(store, p.tenant_id) >= st.max_jobs:
            raise HTTPException(status_code=429, detail="在途任务数已达上限")
        res = jobs.submit(req.question, req.auto_approve,
                          tenant_id=p.tenant_id, owner_id=p.user_id)
        audit.write("analyze.submit", tenant_id=p.tenant_id, actor_id=p.user_id,
                    resource="job", resource_id=res["job_id"], result="queued",
                    ip=_ip(request), request_id=_rid(request))
        return res

    @app.get("/jobs")
    def list_jobs(limit: int = 20, p: Principal = Depends(require_perm("read"))):
        items = jobs.get_store().list(limit, tenant_id=p.tenant_id)
        return {"count": len(items), "jobs": items}

    @app.get("/jobs/{job_id}")
    def get_job(job_id: str, p: Principal = Depends(require_perm("read"))):
        job = jobs.get_store().get(job_id, tenant_id=p.tenant_id)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        return job

    @app.post("/jobs/{job_id}/ticket")
    def job_ticket(job_id: str, p: Principal = Depends(require_perm("read"))):
        if not jobs.get_store().exists(job_id, tenant_id=p.tenant_id):
            raise HTTPException(status_code=404, detail="任务不存在")
        ttl = load_settings().sse_ticket_ttl
        return {"ticket": auth.issue_sse_ticket(job_id, p.tenant_id, p.user_id, ttl),
                "ttl": ttl}

    @app.get("/jobs/{job_id}/events")
    def job_events(job_id: str, request: Request,
                   authorization: str | None = Header(default=None),
                   token: str | None = None, ticket: str | None = None):
        """SSE 流式进度：优先短时 ticket（避免长效 Token 进 URL）；先回放再跟随到终态。"""
        p = resolve_sse(job_id, authorization=authorization, token=token, ticket=ticket)
        request.state.tenant_id, request.state.actor_id = p.tenant_id, p.user_id
        store = jobs.get_store()
        if not store.exists(job_id, tenant_id=p.tenant_id):
            raise HTTPException(status_code=404, detail="任务不存在")

        async def gen():
            cursor, deadline = 0, time.time() + 300
            while time.time() < deadline:
                evs = await run_in_threadpool(store.events_since, job_id, cursor, p.tenant_id)
                for e in evs:
                    cursor = e["seq"]
                    yield f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
                job = await run_in_threadpool(store.get, job_id, p.tenant_id)
                if job and job["status"] in jobs.TERMINAL and not evs:
                    yield f"event: end\ndata: {json.dumps({'status': job['status']}, ensure_ascii=False)}\n\n"
                    return
                await asyncio.sleep(0.2)      # 异步等待，不再占用线程池线程
            yield 'event: end\ndata: {"status": "timeout"}\n\n'

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    # ---------------- 数据接入：按租户命名空间版本化建表，分析链按 live schema 自动可见 ----------------

    @app.post("/datasets", status_code=201)
    def upload_dataset(request: Request,
                       table: str = Form(...), file: UploadFile = File(...),
                       p: Principal = Depends(require_perm("upload"))):
        request.state.tenant_id, request.state.actor_id = p.tenant_id, p.user_id
        raw = file.file.read(datasets.MAX_BYTES + 1)        # 有界读取，超限由 parse_file 拒绝
        try:
            res = datasets.ingest(table, file.filename or "", raw, tenant_id=p.tenant_id)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        audit.write("dataset.upload", tenant_id=p.tenant_id, actor_id=p.user_id,
                    resource="dataset", resource_id=res.get("table"), result="ok",
                    ip=_ip(request), request_id=_rid(request),
                    detail={"rows": res.get("rows"), "version": res.get("version")})
        return res

    @app.get("/datasets")
    def get_datasets(p: Principal = Depends(require_perm("read"))):
        items = datasets.list_datasets(tenant_id=p.tenant_id)
        return {"count": len(items), "datasets": items}

    @app.get("/reports/{name}")
    def report(name: str, request: Request,
               p: Principal = Depends(require_perm("download"))):
        if pathlib.Path(name).name != name:      # 防路径穿越
            raise HTTPException(status_code=400, detail="非法文件名")
        request.state.tenant_id, request.state.actor_id = p.tenant_id, p.user_id
        data = get_object_store(p.tenant_id).get(name)
        if data is None:
            raise HTTPException(status_code=404, detail="不存在")
        media = ("text/markdown; charset=utf-8" if name.endswith(".md")
                 else "image/svg+xml" if name.endswith(".svg")
                 else "application/octet-stream")
        audit.write("report.download", tenant_id=p.tenant_id, actor_id=p.user_id,
                    resource="report", resource_id=name, result="ok",
                    ip=_ip(request), request_id=_rid(request))
        return Response(content=data, media_type=media)

    return app


app = create_app()
