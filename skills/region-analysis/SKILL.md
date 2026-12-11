---
name: region-analysis
description: 各区域销售额分布与占比分析
---
# 区域销售分析

**口径约定**
- 区域来自 `customers.region`，营收按完成订单 `SUM(o.amount)` 汇总。
- 通过 `orders JOIN customers USING(customer_id)` 关联地区，不要从明细表推断。

**标准 SQL**
```sql
SELECT c.region AS region,
       ROUND(SUM(o.amount),2) AS revenue
FROM orders o
JOIN customers c USING(customer_id)
WHERE o.status='completed'
GROUP BY c.region
ORDER BY revenue DESC;
```

**解读要点**
- 给出各区域营收占比并点名头部区域，警惕区域集中度过高。
- 合计应回到整体营收；偏差方向可参照概览技能的总量基准。
