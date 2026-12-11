# 测试夹具：把仓库根加入 sys.path，使 `python -m pytest` 与直接从 tests/ 运行行为一致。
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
