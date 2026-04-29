import json
import os
import psycopg2
from datetime import datetime, timezone

SCHEMA = "t_p37499172_marketplace_bot"
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-User-Id, X-Auth-Token, X-Session-Id",
}


def get_conn():
    return psycopg2.connect(os.environ["DATABASE_URL"])


def ok(data: dict) -> dict:
    return {"statusCode": 200, "headers": {**CORS, "Content-Type": "application/json"}, "body": json.dumps(data, default=str)}


def err(msg: str, status: int = 400) -> dict:
    return {"statusCode": status, "headers": {**CORS, "Content-Type": "application/json"}, "body": json.dumps({"error": msg})}


def get_token(event: dict):
    h = event.get("headers") or {}
    return h.get("X-Auth-Token") or h.get("x-auth-token")


def require_auth(cur, token):
    if not token:
        return None
    cur.execute(
        f"""SELECT s.user_id FROM {SCHEMA}.sessions s
            WHERE s.token = '{token}' AND s.expires_at > NOW()
            LIMIT 1"""
    )
    row = cur.fetchone()
    return str(row[0]) if row else None


def handler(event: dict, context) -> dict:
    """
    Аналитика по платформам.

    GET / — агрегированные данные из БД
      ?platform=all|ozon|wb   (default: all)
      ?period=7|30|90         (дней, default: 30)
    """
    if event.get("httpMethod") == "OPTIONS":
        return {"statusCode": 200, "headers": CORS, "body": ""}

    qs = event.get("queryStringParameters") or {}
    token = get_token(event)

    conn = get_conn()
    cur = conn.cursor()

    user_id = require_auth(cur, token)
    if not user_id:
        return err("Не авторизован", 401)

    platform_filter = (qs.get("platform") or "all").lower()
    try:
        period = int(qs.get("period") or 30)
    except ValueError:
        period = 30

    # WHERE по платформе (lowercase, нормализованные данные)
    if platform_filter in ("ozon", "wb"):
        plat_cond_products = f"AND LOWER(platform) = '{platform_filter}'"
        plat_cond_sales = f"AND LOWER(platform) = '{platform_filter}'"
    else:
        plat_cond_products = ""
        plat_cond_sales = ""

    # ── Агрегаты по товарам из products ─────────────────────────────
    cur.execute(
        f"""SELECT
                LOWER(platform)             AS plat,
                COUNT(*)                    AS product_count,
                SUM(revenue)                AS total_revenue,
                SUM(sales)                  AS total_sales,
                SUM(stock)                  AS total_stock,
                AVG(current_price)          AS avg_price,
                SUM(CASE WHEN stock = 0 THEN 1 ELSE 0 END) AS out_of_stock
            FROM {SCHEMA}.products
            WHERE user_id = '{user_id}' {plat_cond_products}
            GROUP BY LOWER(platform)"""
    )
    by_platform = {}
    for row in cur.fetchall():
        plat = row[0]
        by_platform[plat] = {
            "platform": plat,
            "product_count": int(row[1]),
            "total_revenue": float(row[2] or 0),
            "total_sales": int(row[3] or 0),
            "total_stock": int(row[4] or 0),
            "avg_price": float(row[5] or 0),
            "out_of_stock": int(row[6] or 0),
        }

    # ── Агрегаты из sales_aggregates за period дней ─────────────────
    cur.execute(
        f"""SELECT
                LOWER(platform)     AS plat,
                SUM(total_orders)   AS orders,
                SUM(total_revenue)  AS revenue,
                SUM(total_items)    AS items
            FROM {SCHEMA}.sales_aggregates
            WHERE user_id = '{user_id}'
              AND period_start >= NOW() - INTERVAL '{period} days'
              {plat_cond_sales}
            GROUP BY LOWER(platform)"""
    )
    sales_by_platform = {}
    for row in cur.fetchall():
        sales_by_platform[row[0]] = {
            "orders": int(row[1] or 0),
            "revenue": float(row[2] or 0),
            "items": int(row[3] or 0),
        }

    # ── Месячный chart: последние 12 месяцев из sales_aggregates ────
    cur.execute(
        f"""SELECT
                TO_CHAR(DATE_TRUNC('month', period_start), 'YYYY-MM') AS month,
                LOWER(platform)     AS plat,
                SUM(total_revenue)  AS revenue,
                SUM(total_orders)   AS orders
            FROM {SCHEMA}.sales_aggregates
            WHERE user_id = '{user_id}'
              AND period_start >= NOW() - INTERVAL '12 months'
              {plat_cond_sales}
            GROUP BY 1, 2
            ORDER BY 1"""
    )
    monthly_raw = cur.fetchall()

    # Группируем по месяцу
    monthly: dict = {}
    for row in monthly_raw:
        month, plat, revenue, orders = row[0], row[1], float(row[2] or 0), int(row[3] or 0)
        if month not in monthly:
            monthly[month] = {"month": month, "total_revenue": 0, "total_orders": 0, "ozon": 0, "wb": 0}
        monthly[month]["total_revenue"] += revenue
        monthly[month]["total_orders"] += orders
        if plat == "ozon":
            monthly[month]["ozon"] += revenue
        elif plat == "wb":
            monthly[month]["wb"] += revenue

    monthly_list = sorted(monthly.values(), key=lambda x: x["month"])

    # ── Топ товаров ──────────────────────────────────────────────────
    cur.execute(
        f"""SELECT name, LOWER(platform), sales, revenue, stock, current_price
            FROM {SCHEMA}.products
            WHERE user_id = '{user_id}' {plat_cond_products}
            ORDER BY revenue DESC
            LIMIT 10"""
    )
    top_products = [
        {
            "name": r[0], "platform": r[1],
            "sales": int(r[2] or 0),
            "revenue": float(r[3] or 0),
            "stock": int(r[4] or 0),
            "current_price": float(r[5] or 0),
        }
        for r in cur.fetchall()
    ]

    # ── Последние sync_log ───────────────────────────────────────────
    cur.execute(
        f"""SELECT LOWER(platform), status, products_count, started_at, finished_at
            FROM {SCHEMA}.sync_log
            WHERE user_id = '{user_id}'
            ORDER BY started_at DESC LIMIT 6"""
    )
    sync_log = [
        {
            "platform": r[0], "status": r[1], "products_count": r[2],
            "started_at": str(r[3]), "finished_at": str(r[4]) if r[4] else None,
        }
        for r in cur.fetchall()
    ]

    # ── Сводные метрики ──────────────────────────────────────────────
    total_revenue = sum(v["total_revenue"] for v in by_platform.values())
    total_products = sum(v["product_count"] for v in by_platform.values())
    total_sales = sum(v["total_sales"] for v in by_platform.values())
    total_stock = sum(v["total_stock"] for v in by_platform.values())
    total_out_of_stock = sum(v["out_of_stock"] for v in by_platform.values())
    period_revenue_total = sum(v["revenue"] for v in sales_by_platform.values())
    period_orders_total = sum(v["orders"] for v in sales_by_platform.values())

    # Разбивка ozon vs wb
    ozon_data = by_platform.get("ozon", {"total_revenue": 0, "product_count": 0, "total_sales": 0})
    wb_data = by_platform.get("wb", {"total_revenue": 0, "product_count": 0, "total_sales": 0})
    grand_rev = (ozon_data["total_revenue"] + wb_data["total_revenue"]) or 1

    platform_split = [
        {
            "platform": "ozon",
            "label": "Ozon",
            "revenue": ozon_data["total_revenue"],
            "revenue_pct": round(ozon_data["total_revenue"] / grand_rev * 100, 1),
            "products": ozon_data["product_count"],
            "sales": ozon_data["total_sales"],
        },
        {
            "platform": "wb",
            "label": "Wildberries",
            "revenue": wb_data["total_revenue"],
            "revenue_pct": round(wb_data["total_revenue"] / grand_rev * 100, 1),
            "products": wb_data["product_count"],
            "sales": wb_data["total_sales"],
        },
    ]

    cur.close()
    conn.close()

    return ok({
        "summary": {
            "total_revenue": total_revenue,
            "total_products": total_products,
            "total_sales": total_sales,
            "total_stock": total_stock,
            "out_of_stock": total_out_of_stock,
            "period_revenue": period_revenue_total,
            "period_orders": period_orders_total,
            "period_days": period,
        },
        "by_platform": by_platform,
        "platform_split": platform_split,
        "sales_aggregates": sales_by_platform,
        "monthly_chart": monthly_list,
        "top_products": top_products,
        "sync_log": sync_log,
        "has_data": total_products > 0,
    })
