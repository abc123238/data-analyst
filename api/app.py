# FastAPI 服务层：把分析流水线暴露为 HTTP 接口。
# 启动：uvicorn api.app:app --host 0.0.0.0 --port 8000
import os, json, time, pathlib
from fastapi import FastAPI, Header, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, StreamingResponse, HTMLResponse
from pydantic import BaseModel

import config
from api import service, jobs, datasets
from sandbox.executor import backend_info

app = FastAPI(title="企业数据分析 Multi-Agent", version="1.0.0")


class AnalyzeReq(BaseModel):
    question: str
    auto_approve: bool = True


def _auth(authorization: str | None, token: str | None = None):
    """可选鉴权：设置 API_KEY 时校验 Bearer。SSE 因 EventSource 不能带 header，允许 ?token= 等价传入。"""
    key = os.environ.get("API_KEY")
    if key and authorization != f"Bearer {key}" and token != key:
        raise HTTPException(status_code=401, detail="unauthorized")


@app.get("/", response_class=HTMLResponse)
def index():
    return (config.ROOT / "web" / "index.html").read_text(encoding="utf-8")


@app.get("/health")
def health():
    info = backend_info()
    return {"status": "ok", "sandbox": info["sandbox_backend"],
            "docker_available": info["docker_available"],
            "e2b_available": info["e2b_available"],
            "task_mode": jobs.TASK_MODE()}


@app.post("/analyze")
def analyze(req: AnalyzeReq, authorization: str | None = Header(default=None)):
    _auth(authorization)
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    return service.analyze(req.question, req.auto_approve)


# ---------------- 异步任务：提交即返回，进度可轮询/SSE 订阅 ----------------

@app.post("/analyze/async", status_code=202)
def analyze_async(req: AnalyzeReq, authorization: str | None = Header(default=None)):
    _auth(authorization)
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    return jobs.submit(req.question, req.auto_approve)


@app.get("/jobs")
def list_jobs(limit: int = 20, authorization: str | None = Header(default=None)):
    _auth(authorization)
    items = jobs.JobStore().list(limit)
    return {"count": len(items), "jobs": items}


@app.get("/jobs/{job_id}")
def get_job(job_id: str, authorization: str | None = Header(default=None)):
    _auth(authorization)
    job = jobs.JobStore().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@app.get("/jobs/{job_id}/events")
def job_events(job_id: str, authorization: str | None = Header(default=None),
               token: str | None = None):
    """SSE 流式进度：先回放已产生事件，再跟随后续事件直到任务终态。"""
    _auth(authorization, token)
    store = jobs.JobStore()
    if not store.exists(job_id):
        raise HTTPException(status_code=404, detail="任务不存在")

    def gen():
        cursor, deadline = 0, time.time() + 300
        while time.time() < deadline:
            evs = store.events_since(job_id, cursor)
            for e in evs:
                cursor = e["seq"]
                yield f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
            job = store.get(job_id)
            if job["status"] in jobs.TERMINAL and not evs:
                yield f"event: end\ndata: {json.dumps({'status': job['status']}, ensure_ascii=False)}\n\n"
                return
            time.sleep(0.2)
        yield 'event: end\ndata: {"status": "timeout"}\n\n'

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


# ---------------- 数据接入：上传 CSV/TSV/TXT/JSON/Excel 建表，分析链按 live schema 自动可见 ----------------

@app.post("/datasets", status_code=201)
def upload_dataset(table: str = Form(...), file: UploadFile = File(...),
                   authorization: str | None = Header(default=None)):
    _auth(authorization)
    try:
        return datasets.ingest(table, file.filename or "", file.file.read())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/datasets")
def get_datasets(authorization: str | None = Header(default=None)):
    _auth(authorization)
    items = datasets.list_datasets()
    return {"count": len(items), "datasets": items}


@app.get("/reports/{name}")
def report(name: str):
    if pathlib.Path(name).name != name:      # 防路径穿越
        raise HTTPException(status_code=400, detail="非法文件名")
    p = config.REPORTS / name
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="不存在")
    return FileResponse(str(p))
