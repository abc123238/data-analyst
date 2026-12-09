# 进程级后端的 AST 预检：拒绝网络/子进程/动态执行等逃逸面（docker/e2b 才是强隔离，这里是纵深防御）。
import ast

_BLOCKED_MODULES = {
    "socket", "ssl", "urllib", "urllib2", "urllib3", "http", "httplib", "ftplib",
    "requests", "aiohttp", "subprocess", "multiprocessing", "ctypes", "cffi",
    "pty", "telnetlib", "smtplib", "pickle", "marshal", "shelve",
}
_BLOCKED_CALLS = {("os", "system"), ("os", "popen"), ("os", "execv"), ("os", "execve"),
                  ("os", "spawnv"), ("os", "spawnl"), ("os", "fork"),
                  ("builtins", "eval"), ("builtins", "exec"), ("builtins", "__import__")}


def check(code: str) -> None:
    """发现明显逃逸面则抛 ValueError；解析失败交给沙箱运行时自然报错。"""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                root = a.name.split(".")[0]
                if root in _BLOCKED_MODULES:
                    bad.append(f"import {a.name}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in _BLOCKED_MODULES:
                bad.append(f"from {node.module} import ...")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                if (fn.value.id, fn.attr) in _BLOCKED_CALLS:
                    bad.append(f"{fn.value.id}.{fn.attr}()")
            elif isinstance(fn, ast.Name) and fn.id in ("eval", "exec", "__import__"):
                bad.append(f"{fn.id}()")
    if bad:
        raise ValueError("沙箱预检拒绝：代码含受限能力 " + ", ".join(sorted(set(bad))))
