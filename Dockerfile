FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先装依赖以利用镜像层缓存
COPY requirements-api.txt requirements-enterprise.txt ./
RUN pip install -r requirements-api.txt
# 企业模式（Postgres/S3 适配器）按需安装，不增大 demo 镜像体积
ARG INSTALL_ENTERPRISE=0
RUN if [ "$INSTALL_ENTERPRISE" = "1" ]; then pip install -r requirements-enterprise.txt; fi

COPY . .

# 非 root 运行
RUN useradd -m appuser && chown -R appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health',timeout=2).status==200 else 1)"

# 容器内默认进程级沙箱；真隔离请改用 E2B 或挂载 docker socket
CMD ["uvicorn", "api.app:app", "--host", "0.0.0.0", "--port", "8000"]
