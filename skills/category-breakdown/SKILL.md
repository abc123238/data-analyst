---
name: category-breakdown
description: 各品类销售额与占比结构分析
---
# 品类结构分析

**口径约定**
- 金额从 `order_items` 的 `quantity * unit_price` 汇总，关联 `products.category`。
- 只统计完成订单。

**标准 SQL**
```sql
SELECT p.category AS category,
       ROUND(SUM(oi.quantity*oi.unit_price),2) AS revenue
FROM order_items oi
JOIN products p USING(product_id)
JOIN orders  o USING(order_id)
WHERE o.status='completed'
GROUP BY p.category
ORDER BY revenue DESC;
```

**解读要点**
- 计算各品类营收占总额比例，识别头部品类与长尾品类。
- 头部品类集中度过高意味着经营风险集中。
