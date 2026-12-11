# 可插拔执行沙箱：process（进程级，零依赖兜底）/ docker（容器真隔离）/ e2b（远程，可选）。
# demo 下不可用自动降级 process；企业模式（或 SANDBOX_REQUIRE_ISOLATION=1）拒绝降级，缺强隔离即报错。
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

IMAGE = lambda: os.environ.get("SANDBOX_IMAGE", "python:3.12-slim")  # noqa: E731
_docker_ok = None  # 缓存 docker 可用性


def _module_available(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _docker_available() -> bool:
    global _docker_ok
    if _docker_ok is not None:
        return _docker_ok
    exe = shutil.which("docker")
    if not exe:
        _docker_ok = False
        return _docker_ok
    try:
        p = subprocess.run([exe, "info"], capture_output=True, timeout=5)
        _docker_ok = (p.returncode == 0)
    except Exception:
        _docker_ok = False
    return _docker_ok


def _image_present() -> bool:
    exe = shutil.which("docker")
    if not exe:
        return False
    try:
        p = subprocess.run([exe, "image", "inspect", IMAGE()], capture_output=True, timeout=10)
        return p.returncode == 0
    except Exception:
        return False


def backend_info() -> dict:
    return {"sandbox_backend": os.environ.get("SANDBOX_BACKEND", "process"),
            "docker_available": _docker_available(),
            "docker_image": IMAGE(),
            "docker_image_present": _image_present() if _docker_available() else False,
            "e2b_available": _module_available("e2b_code_interpreter")}


def _enterprise_mode() -> bool:
    return os.environ.get("ENTERPRISE_MODE", "0").strip().lower() not in \
        ("0", "", "false", "no", "off")


def _require_isolation() -> bool:
    # 企业模式默认强制强隔离：不依赖运维额外配置 SANDBOX_REQUIRE_ISOLATION
    return _enterprise_mode() or os.environ.get("SANDBOX_REQUIRE_ISOLATION", "0").strip().lower() not in \
        ("0", "", "false", "no", "off")


def _resolved_backend() -> str:
    backend = os.environ.get("SANDBOX_BACKEND", "process").lower()
    if backend == "docker" and _docker_available():
        return "docker"
    if backend == "e2b" and _module_available("e2b_code_interpreter") and os.environ.get("E2B_API_KEY"):
        return "e2b"
    return "process"


def assert_isolated(refresh: bool = True) -> str:
    """强隔离自检：解析不到 docker/e2b 就抛错（企业启动 fail-closed 调用）。"""
    global _docker_ok
    if refresh:
        _docker_ok = None
    backend = _resolved_backend()
    if backend == "process":
        raise RuntimeError("沙箱未提供强隔离：需 docker daemon 可用，或 e2b 驱动 + E2B_API_KEY")
    return backend


def _prepare(code: str, inputs):
    work = pathlib.Path(tempfile.mkdtemp(prefix="sandbox_"))
    (work / "main.py").write_text(code, encoding="utf-8")
    if inputs is not None:
        (work / "input.json").write_text(json.dumps(inputs, ensure_ascii=False), encoding="utf-8")
    return work


def _collect(work: pathlib.Path) -> dict:
    files = {}
    for f in work.iterdir():
        if f.name in ("main.py", "input.json") or not f.is_file():
            continue
        try:
            files[f.name] = f.read_text(encoding="utf-8")
        except Exception:
            pass
    return files


# ---------------- 进程级后端（默认，零依赖） ----------------
def _run_process(code, inputs, timeout):
    from sandbox import guard
    try:
        guard.check(code)              # 进程级后端：先拒绝明显逃逸面
    except ValueError as e:
        return {"ok": False, "error": str(e), "stdout": "", "stderr": "",
                "files": {}, "elapsed": 0.0, "backend": "process"}
    work = _prepare(code, inputs)
    env = {"PYTHONIOENCODING": "utf-8", "SANDBOX": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "PATH": os.environ.get("PATH", ""), "SystemRoot": os.environ.get("SystemRoot", ""),
           "TEMP": os.environ.get("TEMP", ""), "TMP": os.environ.get("TMP", "")}
    t0 = time.time()
    try:
        try:
            p = subprocess.run([sys.executable, "main.py"], cwd=work, env=env,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
            out, err, rc = p.stdout, p.stderr, p.returncode
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "执行超时", "stdout": "", "stderr": "",
                    "files": {}, "elapsed": timeout, "backend": "process"}
        return {"ok": rc == 0, "stdout": out, "stderr": err, "files": _collect(work),
                "elapsed": round(time.time() - t0, 3), "backend": "process"}
    finally:
        shutil.rmtree(work, ignore_errors=True)   # 用完即删，避免长期运行把磁盘堆满


# ---------------- 容器后端（真隔离：无网络/限内存CPU/只读根） ----------------
def _run_docker(code, inputs, timeout):
    work = _prepare(code, inputs)
    exe = shutil.which("docker") or "docker"
    cmd = [exe, "run", "--rm", "--network=none", "--memory", "256m", "--cpus", "1",
           "--pids-limit", "64", "--read-only", "--tmpfs", "/tmp:rw,size=64m",
           "-e", "PYTHONIOENCODING=utf-8", "-e", "PYTHONDONTWRITEBYTECODE=1",
           "-v", f"{work}:/work", "-w", "/work", IMAGE(), "python", "main.py"]
    t0 = time.time()
    try:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout + 10)
            out, err, rc = p.stdout, p.stderr, p.returncode
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "容器执行超时", "stdout": "", "stderr": "",
                    "files": {}, "elapsed": timeout, "backend": "docker"}
        return {"ok": rc == 0, "stdout": out, "stderr": err, "files": _collect(work),
                "elapsed": round(time.time() - t0, 3), "backend": "docker"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------- E2B 远程后端（可选，需 E2B_API_KEY） ----------------
def _run_e2b(code, inputs, timeout):
    if not _module_available("e2b_code_interpreter"):
        raise RuntimeError("未安装 e2b，请 pip install e2b-code-interpreter")
    key = os.environ.get("E2B_API_KEY")
    if not key:
        raise RuntimeError("缺少 E2B_API_KEY")
    from e2b_code_interpreter import Sandbox
    shim = ""
    if inputs is not None:
        shim = "import json\nopen('input.json','w',encoding='utf-8').write(json.dumps(%s, ensure_ascii=False))\n" % json.dumps(inputs, ensure_ascii=False)
    t0 = time.time()
    with Sandbox(api_key=key) as sbx:
        res = sbx.run_code(shim + code, timeout=timeout)
        files = {}
        for name in ("chart.svg", "out.txt"):
            try:
                files[name] = sbx.files.read(name)
            except Exception:
                pass
    err = getattr(res, "error", None)          # 远程执行失败必须如实上报，不能假成功
    return {"ok": not err, "error": str(err) if err else "",
            "stdout": "\n".join(getattr(res, "logs", {}).get("stdout", []) or []),
            "stderr": "", "files": files, "elapsed": round(time.time() - t0, 3), "backend": "e2b"}


def run_python(code: str, inputs: dict | None = None, timeout: int = 15) -> dict:
    """按 SANDBOX_BACKEND 选择后端；demo 不可用时降级 process，强隔离模式下直接报错。"""
    if _require_isolation() and _resolved_backend() == "process":
        raise RuntimeError("强隔离要求下沙箱无法提供 docker/e2b（ENTERPRISE_MODE=1 或 "
                           "SANDBOX_REQUIRE_ISOLATION=1，拒绝降级 process）")
    backend = os.environ.get("SANDBOX_BACKEND", "process").lower()
    if backend == "docker":
        if _docker_available():
            return _run_docker(code, inputs, timeout)
        r = _run_process(code, inputs, timeout)
        r["degraded_from"] = "docker(不可用→process)"
        return r
    if backend == "e2b":
        try:
            return _run_e2b(code, inputs, timeout)
        except Exception as e:
            if _require_isolation():
                raise RuntimeError(f"强隔离要求下 e2b 执行失败，拒绝降级 process：{e}")
            r = _run_process(code, inputs, timeout)
            r["degraded_from"] = f"e2b({e}→process)"
            return r
    return _run_process(code, inputs, timeout)
