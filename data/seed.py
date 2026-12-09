# 生成演示用零售数据库（纯标准库，固定随机种子，结果可复现，无需联网下载）
import sqlite3, random, pathlib, datetime as dt

import config


def build():
    DB = config.analytics_path()      # 动态路径：尊重 config.DATA（含 selftest monkeypatch）
    DB.parent.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        DB.unlink()
    rnd = random.Random(20261130)  # 固定种子，保证每次数据一致，评测可回归
    con = sqlite3.connect(DB)
    c = con.cursor()
    c.executescript("""
    CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, name TEXT, region TEXT, signup_date TEXT);
    CREATE TABLE products(product_id INTEGER PRIMARY KEY, name TEXT, category TEXT, price REAL);
    CREATE TABLE orders(order_id INTEGER PRIMARY KEY, customer_id INTEGER, order_date TEXT, status TEXT, amount REAL);
    CREATE TABLE order_items(item_id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER, quantity INTEGER, unit_price REAL);
    """)

    regions = ["华东", "华南", "华北", "西部"]
    cats = {"数码": (800, 6000), "家居": (100, 1500), "服饰": (50, 800), "食品": (10, 300)}

    # 客户
    for i in range(1, 121):
        c.execute("INSERT INTO customers VALUES(?,?,?,?)", (
            i, f"客户{i:03d}", rnd.choice(regions),
            f"2023-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}"))

    # 商品 30 个
    pid = 0
    price_by_id = {}
    for cat, (lo, hi) in cats.items():
        for k in range(8):
            pid += 1
            price = round(rnd.uniform(lo, hi), 2)
            price_by_id[pid] = price
            c.execute("INSERT INTO products VALUES(?,?,?,?)", (pid, f"{cat}商品{k + 1}", cat, price))

    # 订单：2024-01 至 2025-12 共 24 个月，带季节性（11/12 月偏高）
    oid = 0
    for m in range(24):
        y, mo = 2024 + m // 12, (m % 12) + 1
        base = 18 + (10 if mo in (11, 12) else 0) + rnd.randint(-4, 4)
        for _ in range(max(6, base)):
            oid += 1
            cust = rnd.randint(1, 120)
            date = f"{y}-{mo:02d}-{rnd.randint(1, 28):02d}"
            status = "completed" if rnd.random() < 0.93 else "refunded"
            amount = 0.0
            items = []
            for _ in range(rnd.randint(1, 3)):
                prod = rnd.randint(1, 30)
                qty = rnd.randint(1, 4)
                price = price_by_id[prod]
                amount += price * qty
                items.append((prod, qty, price))
            c.execute("INSERT INTO orders VALUES(?,?,?,?,?)", (oid, cust, date, status, round(amount, 2)))
            for prod, qty, price in items:
                c.execute("INSERT INTO order_items VALUES(NULL,?,?,?,?)", (oid, prod, qty, price))

    con.commit()
    n_orders = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    con.close()
    print(f"已生成演示库：{DB}（订单 {n_orders} 条）")


if __name__ == "__main__":
    build()
