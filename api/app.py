# FastAPI 服务层：把分析流水线暴露为 HTTP 接口。
# 启动：uvicorn api.app:app --host 0.0.0.0 --port 8000
import os, pathlib
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

import config
from api import service
from sandbox.executor import backend_info

app = FastAPI(title="企业数据分析 Multi-Agent", version="1.0.0")


class AnalyzeReq(BaseModel):
    question: str
    auto_approve: bool = True


def _auth(authorization: str | None):
    """可选鉴权：设置了 API_KEY 时校验 Bearer。"""
    key = os.environ.get("API_KEY")
    if key and authorization != f"Bearer {key}":
        raise HTTPException(status_code=401, detail="unauthorized")


@app.get("/health")
def health():
    info = backend_info()
    return {"status": "ok", "sandbox": info["sandbox_backend"],
            "docker_available": info["docker_available"],
            "e2b_available": info["e2b_available"]}


@app.post("/analyze")
def analyze(req: AnalyzeReq, authorization: str | None = Header(default=None)):
    _auth(authorization)
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    return service.analyze(req.question, req.auto_approve)


@app.get("/reports/{name}")
def report(name: str):
    if pathlib.Path(name).name != name:      # 防路径穿越
        raise HTTPException(status_code=400, detail="非法文件名")
    p = config.REPORTS / name
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="不存在")
    return FileResponse(str(p))
