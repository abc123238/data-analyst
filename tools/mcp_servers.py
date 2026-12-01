# 将工具暴露为标准 MCP server（可选）。需先 `pip install mcp` 再运行：
#   python -m tools.mcp_servers db     # 只读 SQL + schema，端口 8001
#   python -m tools.mcp_servers py     # 沙箱 Python 执行，端口 8002
# 未安装 mcp 时给出提示而非报错，保证主流程不受影响。
import sys


def main():
    try:
        from mcp.server.fastmcp import FastMCP
    except Exception:
        print("未安装 mcp，运行 `pip install mcp` 后重试")
        return

    from tools import db as dbmod
    from tools import pyexec

    which = sys.argv[1] if len(sys.argv) > 1 else "db"
    if which == "db":
        mcp = FastMCP("db-tools", host="0.0.0.0", port=8001)

        @mcp.tool()
        def run_sql(sql: str) -> dict:
            """只读执行 SQLite 查询（危险语句会被拒绝）"""
            return dbmod.query(sql)

        @mcp.tool()
        def schema() -> str:
            """返回数据库表结构"""
            return dbmod.schema_summary()

        mcp.run(transport="streamable-http")
    else:
        mcp = FastMCP("py-tools", host="0.0.0.0", port=8002)

        @mcp.tool()
        def run_python(code: str) -> dict:
            """在隔离沙箱中执行 Python 并返回产物"""
            return pyexec.run(code)

        mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
