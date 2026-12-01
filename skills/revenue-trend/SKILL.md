---
name: revenue-trend
description: 月度营收趋势分析，含累计变化与峰值月份
---
# 营收趋势分析

**口径约定**
- 只统计 `orders.status = 'completed'` 的订单（排除退款）。
- 按 `substr(order_date,1,7)` 聚合成月。

**标准 SQL**
```sql
SELECT substr(order_date,1,7) AS month,
       ROUND(SUM(amount),2) AS revenue
FROM orders
WHERE status='completed'
GROUP BY month
ORDER BY month;
```

**解读要点**
- 关注整体走势是上升还是下滑，识别峰值月（通常在大促月）。
- 注意首尾月是否为不完整月，避免误判增长率。
