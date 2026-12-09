---
name: revenue-trend
description: 月度营收趋势分析，含累计变化与峰值月份
---
# 营收趋势分析

**口径约定**
- 只统计 `orders.status = 'completed'` 的订单（排除退款）。
- 按 `substr(order_date,1,7)` 聚合成月。
- **默认覆盖全部月份**：除非用户明确给出了时间范围（如「2025 年」「Q3」「2025-09 之后」），
  不要自己加 `order_date >= ...` 之类的日期过滤，也不要加 `LIMIT`。
  用户说「近两年」「最近」这类相对说法时，取库内全量月份即可。

**标准 SQL**
```sql
SELECT substr(order_date,1,7) AS month,
       ROUND(SUM(amount),2) AS revenue,
       ROUND((SUM(amount) - LAG(SUM(amount)) OVER (ORDER BY substr(order_date,1,7)))
             * 100.0 / LAG(SUM(amount)) OVER (ORDER BY substr(order_date,1,7)), 1) AS mom_pct
FROM orders
WHERE status='completed'
GROUP BY month
ORDER BY month;
```

**解读要点**
- 关注整体走势是上升还是下滑，识别峰值月（通常在大促月）——结论里要**点名**是哪个月，别只写数值。
- 问「同比/环比」时，环比看 `mom_pct`；同比用当年月份与 12 个月前的同月份对比。
