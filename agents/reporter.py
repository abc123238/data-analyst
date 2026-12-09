# 汇总智能体：把各子 agent 的摘要聚合成带图表的 Markdown 报告。图表渲染也走沙箱（执行受限代码产图）。
import datetime
import uuid
import config
from tools import pyexec

# 在沙箱里执行的纯标准库 SVG 绘图脚本（不依赖 matplotlib，保证开箱即跑）
_CHART_CODE = r'''
import json
d = json.load(open("input.json", encoding="utf-8"))
labels, values, title, kind = d["labels"], d["values"], d.get("title","图"), d.get("kind","bar")
W, H, L, R, T, B = 720, 360, 60, 20, 40, 60
pw, ph = W-L-R, H-T-B
mx = max(values) if values else 1
mx = mx or 1
n = len(values)
def x(i): return L + (pw*(i+0.5)/n if kind=="bar" else pw*i/max(1,n-1))
def y(v): return T+ph - ph*v/mx
svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" font-family="sans-serif">',
       f'<rect width="{W}" height="{H}" fill="white"/>',
       f'<text x="{L}" y="24" font-size="16" fill="#111">{title}</text>',
       f'<line x1="{L}" y1="{T+ph}" x2="{W-R}" y2="{T+ph}" stroke="#888"/>',
       f'<line x1="{L}" y1="{T}" x2="{L}" y2="{T+ph}" stroke="#888"/>']
if kind == "bar":
    bw = pw/n*0.6
    for i,(la,v) in enumerate(zip(labels, values)):
        cx, h = x(i), ph*v/mx
        svg.append(f'<rect x="{cx-bw/2:.1f}" y="{T+ph-h:.1f}" width="{bw:.1f}" height="{h:.1f}" fill="#4f7cff"/>')
        svg.append(f'<text x="{cx:.1f}" y="{T+ph-h-4:.1f}" font-size="10" text-anchor="middle" fill="#333">{int(v)}</text>')
        if n <= 14 or i % 2 == 0:
            svg.append(f'<text x="{cx:.1f}" y="{T+ph+16:.1f}" font-size="9" text-anchor="middle" fill="#555">{la}</text>')
else:
    pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i,v in enumerate(values))
    svg.append(f'<polyline points="{pts}" fill="none" stroke="#4f7cff" stroke-width="2"/>')
    for i,v in enumerate(values):
        svg.append(f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="2.5" fill="#4f7cff"/>')
    step = max(1, n//8)
    for i,la in enumerate(labels):
        if i % step == 0:
            svg.append(f'<text x="{x(i):.1f}" y="{T+ph+16:.1f}" font-size="9" text-anchor="middle" fill="#555">{la}</text>')
svg.append("</svg>")
open("chart.svg","w",encoding="utf-8").write("\n".join(svg))
print("ok")
'''

_SERIES = {
    "revenue-trend": ("month", "line", "月度营收趋势"),
    "category-breakdown": ("category", "bar", "各品类销售额"),
    "region-analysis": ("region", "bar", "各区域销售额"),
}


def _render_chart(finding: dict) -> dict | None:
    skill = finding["skill"]
    if skill not in _SERIES or not finding["rows"]:
        return None
    key, kind, title = _SERIES[skill]
    labels = [r[key] for r in finding["rows"]]
    values = [r["revenue"] for r in finding["rows"]]
    res = pyexec.run(_CHART_CODE, {"labels": labels, "values": values, "kind": kind, "title": title})
    if res["ok"] and "chart.svg" in res["files"]:
        return {"title": title, "svg": res["files"]["chart.svg"]}
    return None


def compose(question: str, findings: list, llm=None, tenant_id: str = "demo") -> dict:
    from storage.factory import get_object_store
    store = get_object_store(tenant_id)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    uniq = f"{ts}_{uuid.uuid4().hex[:8]}"     # 秒级时间戳 + 随机后缀：并发任务不会互相覆盖
    report_name = f"report_{uniq}.md"
    md = [f"# 数据分析报告", "", f"**问题：** {question}", "", f"生成时间：{ts}", ""]

    metrics = {}
    ov = [f for f in findings if f["skill"] == "overview"]
    if ov and ov[0]["rows"]:
        r = ov[0]["rows"][0]
        metrics = {"total_revenue": r["revenue"], "order_count": r["order_count"], "aov": r["aov"]}
        md += ["## 整体概览", "",
               f"- 完成订单数：**{r['order_count']}**",
               f"- 总营收：**¥{r['revenue']:,.2f}**",
               f"- 客单价：**¥{r['aov']:,.2f}**", ""]

    charts = []
    for f in findings:
        if f["skill"] == "overview":
            continue
        md += [f"## {f['sub_question']}", "", f"- 结论：{f['summary']}", ""]
        cols = f["columns"]
        if not cols or not f["rows"]:
            md.append("_（本维度未取得数据）_\n")
            continue
        md.append("| " + " | ".join(cols) + " |")
        md.append("| " + " | ".join(["---"] * len(cols)) + " |")
        # 时间序列要跟结论的时间范围对得上：24 个月全列，别让表格停在半截而摘要写到年底
        cap = 24 if f["skill"] == "revenue-trend" else 12
        shown = f["rows"][:cap]
        for row in shown:
            md.append("| " + " | ".join(str(row[c]) for c in cols) + " |")
        md.append("")
        if len(f["rows"]) > len(shown):
            md.append(f"_（共 {len(f['rows'])} 行，此处仅列前 {len(shown)} 行，完整数据见图表）_\n")
        ch = _render_chart(f)
        if ch:
            chart_name = f"report_{uniq}_{f['skill']}.svg"
            store.put(chart_name, ch["svg"], "image/svg+xml")
            md += [f"![{ch['title']}]({chart_name})", ""]
            charts.append(chart_name)

    markdown = "\n".join(md)
    store.put(report_name, markdown, "text/markdown; charset=utf-8")
    return {"question": question, "findings": findings, "metrics": metrics,
            "report_path": store.uri(report_name), "charts": charts, "markdown": markdown,
            "tenant_id": tenant_id, "report_name": report_name}
