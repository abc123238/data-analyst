# Chinook 真实数据案例（2026-12-11 11:06:50）

- 数据：`data/chinook/Chinook_Sqlite.sqlite`（11 张表，412 张发票，2021-01-01 ~ 2025-12-22；公开示例库，不入库）
- 路径：外部库分流 → 语义块 `auto:sqlite_values` → `plan_external` → free-query 单轮探查
- 模型：`deepseek-chat`，温度 `0.0`；复核：独立参考 SQL + `same_result`（行数一致、顺序无关、数值容差 1e-4）

## 案例 1：国家营收 Top10

**问题**：按账单国家统计总营收和付费客户数（客户去重），列出营收最高的 10 个国家，输出 country、revenue、customers 三列，按营收降序。

**设计**：考察单表聚合 + Top-N 截断 + 去重计数

**复核**：✅ PASS（参考 SQL 10 行 / 流水线 10 行；耗时 2.4s）

**流水线生成的 SQL**：

```sql
SELECT BillingCountry AS country, ROUND(SUM(Total),2) AS revenue, COUNT(DISTINCT CustomerId) AS customers FROM Invoice GROUP BY BillingCountry ORDER BY revenue DESC LIMIT 10
```

**结论**：共 10 行；首行 country=USA，revenue=523.06，customers=13

**过程**：2 步，stopped=final，degraded=False，repair_mode=none

| country | revenue | customers |
|---|---|---|
| USA | 523.06 | 13 |
| Canada | 303.96 | 8 |
| France | 195.1 | 5 |
| Brazil | 190.1 | 5 |
| Germany | 156.48 | 4 |
| United Kingdom | 112.86 | 3 |
| Czech Republic | 90.24 | 2 |
| Portugal | 77.24 | 2 |
| India | 75.26 | 2 |
| Chile | 46.62 | 1 |


_报告文件：`reports/report_20261211_110653_3eca7e7c.md`_

## 案例 2：2024 年月度营收

**问题**：统计 2024 年每个月的营收合计（按 Invoice 的发票日期），输出 month（YYYY-MM）与 revenue 两列，按月份升序。

**设计**：考察日期字段的真实格式识别（InvoiceDate 为 'YYYY-MM-DD 00:00:00'）+ 月份聚合

**复核**：✅ PASS（参考 SQL 12 行 / 流水线 12 行；耗时 2.3s）

**流水线生成的 SQL**：

```sql
SELECT strftime('%Y-%m', InvoiceDate) AS month, ROUND(SUM(Total), 2) AS revenue FROM Invoice WHERE strftime('%Y', InvoiceDate) = '2024' GROUP BY month ORDER BY month ASC;
```

**结论**：共 12 行；首行 month=2024-01，revenue=37.62

**过程**：2 步，stopped=final，degraded=False，repair_mode=none

| month | revenue |
|---|---|
| 2024-01 | 37.62 |
| 2024-02 | 37.62 |
| 2024-03 | 37.62 |
| 2024-04 | 37.62 |
| 2024-05 | 37.62 |
| 2024-06 | 37.62 |
| 2024-07 | 39.62 |
| 2024-08 | 47.62 |
| 2024-09 | 46.71 |
| 2024-10 | 42.62 |
| 2024-11 | 37.62 |
| 2024-12 | 37.62 |


_报告文件：`reports/report_20261211_110655_9554f710.md`_

## 案例 3：品类（Genre）销售额 Top10

**问题**：按音乐类型统计销售额（InvoiceLine 的单价×数量），列出销售额最高的 10 个类型，输出 genre、revenue 两列，按销售额降序。

**设计**：考察三表 JOIN 与「行项目金额」口径（InvoiceLine 而非 Invoice.Total 分摊）

**复核**：✅ PASS（参考 SQL 10 行 / 流水线 10 行；耗时 2.7s）

**流水线生成的 SQL**：

```sql
SELECT g.Name AS genre, ROUND(SUM(il.UnitPrice * il.Quantity), 2) AS revenue FROM InvoiceLine il JOIN Track t ON il.TrackId = t.TrackId JOIN Genre g ON t.GenreId = g.GenreId GROUP BY g.GenreId, g.Name ORDER BY revenue DESC LIMIT 10;
```

**结论**：共 10 行；首行 genre=Rock，revenue=826.65

**过程**：2 步，stopped=final，degraded=False，repair_mode=none

| genre | revenue |
|---|---|
| Rock | 826.65 |
| Latin | 382.14 |
| Metal | 261.36 |
| Alternative & Punk | 241.56 |
| TV Shows | 93.53 |
| Jazz | 79.2 |
| Blues | 60.39 |
| Drama | 57.71 |
| R&B/Soul | 40.59 |
| Classical | 40.59 |


_报告文件：`reports/report_20261211_110658_ab0c7c57.md`_

## 汇总

- 复核通过：**3/3**
- LLM 调用 6 次；token 11174+989；成本 $0.0018；延迟 p50 1113.633ms / p95 1568.761ms
- 端到端耗时 7.5s；追踪导出器 jsonl
