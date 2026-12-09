# 本地对象存储：把对象 key 映射到租户报告目录；防路径穿越。
import pathlib


def _safe_parts(key: str) -> list[str]:
    parts = pathlib.PurePosixPath(str(key).replace("\\", "/")).parts
    if not parts or any(p in ("", ".", "..") for p in parts) or pathlib.PurePosixPath(key).is_absolute():
        raise ValueError(f"非法对象 key：{key}")
    return list(parts)


class LocalObjectStore:
    def __init__(self, root: pathlib.Path):
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, key: str) -> pathlib.Path:
        p = self.root.joinpath(*_safe_parts(key))
        resolved = p.resolve()
        if self.root.resolve() not in resolved.parents and resolved != self.root.resolve():
            raise ValueError(f"对象 key 越界：{key}")
        return p

    def put(self, key: str, data: bytes | str, content_type: str = "text/plain") -> str:
        p = self.path_for(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_bytes(data)
        return self.uri(key)

    def get(self, key: str) -> bytes | None:
        p = self.path_for(key)
        return p.read_bytes() if p.is_file() else None

    def exists(self, key: str) -> bool:
        return self.path_for(key).is_file()

    def delete(self, key: str) -> bool:
        p = self.path_for(key)
        if p.is_file():
            p.unlink()
            return True
        return False

    def iter_prefix(self, prefix: str = "") -> list[str]:
        base = self.root
        out = []
        for p in base.rglob("*"):
            if p.is_file():
                rel = p.relative_to(base).as_posix()
                if rel.startswith(prefix):
                    out.append(rel)
        return out

    def uri(self, key: str) -> str:
        return str(self.path_for(key))
