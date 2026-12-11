---
name: overview
description: 整体营收概览，完成订单数、总营收与客单价
---
# 整体营收概览

**口径约定**
- 只统计 `orders.status = 'completed'` 的订单（排除退款与取消）。
- 总营收 = `SUM(amount)`；客单价 = 营收 / 完成订单数（即 `AVG(amount)`）。
- 订单数与营收必须来自同一过滤条件，避免「营收对、单数错」。

**标准 SQL**
```sql
SELECT COUNT(*) AS order_count,
       ROUND(SUM(amount),2) AS revenue,
       ROUND(AVG(amount),2) AS aov
FROM orders
WHERE status='completed';
```

**解读要点**
- 这是所有维度分析的基准：各维度合计应回到这里的总量，偏差超过 0.5% 说明口径不一致。
- 客单价是高频追问点，概览里直接给出，别等用户再问。
