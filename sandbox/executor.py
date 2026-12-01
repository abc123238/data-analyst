# 执行沙箱：临时工作目录 + 环境变量白名单(不泄漏密钥) + 超时硬杀，限制爆炸半径
import subprocess, sys, tempfile, pathlib, json, os, time


def run_python(code: str, inputs: dict | None = None, timeout: int = 15) -> dict:
    """在隔离的临时目录执行一段 Python，返回 stdout/stderr 与产物文件。

    说明：这是「进程级」沙箱，适合演示 blast-radius 控制；
    生产环境应替换为容器 / gVisor / Firecracker / E2B 等真隔离。
    """
    work = pathlib.Path(tempfile.mkdtemp(prefix="sandbox_"))
    (work / "main.py").write_text(code, encoding="utf-8")
    if inputs is not None:
        (work / "input.json").write_text(json.dumps(inputs, ensure_ascii=False), encoding="utf-8")

    # 只放行必要的环境变量，避免把 API Key 等敏感信息带进沙箱
    env = {
        "PYTHONIOENCODING": "utf-8",
        "SANDBOX": "1",
        "PATH": os.environ.get("PATH", ""),
        "SystemRoot": os.environ.get("SystemRoot", ""),
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
    }
    t0 = time.time()
    try:
        p = subprocess.run(
            [sys.executable, "main.py"], cwd=work, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        out, err, rc = p.stdout, p.stderr, p.returncode
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "执行超时", "stdout": "", "stderr": "",
                "files": {}, "elapsed": timeout}

    files = {}
    for f in work.iterdir():
        if f.name in ("main.py", "input.json") or not f.is_file():
            continue
        try:
            files[f.name] = f.read_text(encoding="utf-8")
        except Exception:
            pass
    return {"ok": rc == 0, "stdout": out, "stderr": err,
            "files": files, "elapsed": round(time.time() - t0, 3)}
