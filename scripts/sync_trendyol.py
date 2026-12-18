#!/usr/bin/env python3
"""
Oriva Trendyol Store Live Sync Script.
Reads credentials exclusively from environment variables (GitHub Actions Secrets),
fetches real orders and return claims from Trendyol Seller API, strips PII,
translates cancel/return reasons to Arabic, and writes data/store-data.json.
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

RIYADH_TZ = timezone(timedelta(hours=3))

CANCEL_REASON_MAP = {
    "Stok tükendi": "نفاد المخزون",
    "Out of stock": "نفاد المخزون",
    "Mücbir sebep": "ظرف طارئ / قاهر",
    "Force majeure": "ظرف طارئ / قاهر",
    "Hatalı görsel/barkod/adet": "خطأ في الباركود أو الكمية أو الصورة",
    "Hatalı fiyat": "خطأ في السعر",
    "Müşteri iptali": "إلغاء من العميل",
    "Customer cancellation": "إلغاء من العميل",
    "Tedarik edilemedi": "تعذر التوريد",
    "Kargo kaynaklı": "مشكلة من شركة الشحن",
}

CANCELLED_BY_MAP = {
    "seller": "إلغاء من المتجر",
    "customer": "إلغاء من العميل",
    "trendyol": "إلغاء من ترينديول",
    "system": "إلغاء تلقائي من النظام",
}

RETURN_REASON_MAP = {
    "Incorrect product was sent": "تم إرسال منتج خاطئ",
    "Too small": "المقاس صغير جداً",
    "Too big": "المقاس كبير جداً",
    "Defective product was sent": "منتج تالف أو به عيب",
    "Damaged product": "منتج تالف أثناء الشحن",
    "Changed my mind": "تغيير رأي العميل",
    "I believe this item is not original": "شك العميل في أصالة المنتج",
    "Compensation": "تعويض شحن / تالف",
    "Missing item": "نقص في محتويات الطلب",
    "Not as described": "مختلف عن الوصف",
    "Late delivery": "تأخر التوصيل",
}


def api_get(url: str, headers: dict):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code} for {url}: {e.read().decode('utf-8', errors='ignore')[:200]}", file=sys.stderr)
        return None
    except Exception as e:
        print(f"Request error for {url}: {e}", file=sys.stderr)
        return None


def fmt_ts(ms):
    if not ms:
        return "", ""
    dt = datetime.fromtimestamp(ms / 1000.0, tz=RIYADH_TZ)
    return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M")


def translate_cancel_reason(raw: str) -> str:
    if not raw:
        return ""
    raw_s = raw.strip()
    if raw_s in CANCEL_REASON_MAP:
        return CANCEL_REASON_MAP[raw_s]
    low = raw_s.lower()
    if "stok" in low or "stock" in low:
        return "نفاد المخزون"
    if "mücbir" in low or "force" in low:
        return "ظرف طارئ / قاهر"
    if "barkod" in low or "görsel" in low or "adet" in low:
        return "خطأ في الباركود أو الكمية أو الصورة"
    if "fiyat" in low or "price" in low:
        return "خطأ في السعر"
    return raw_s


def translate_cancelled_by(raw: str) -> str:
    if not raw:
        return ""
    return CANCELLED_BY_MAP.get(raw.strip().lower(), raw.strip())


def translate_return_reason(raw: str) -> str:
    if not raw:
        return "سبب غير محدد"
    raw_s = raw.strip()
    if raw_s in RETURN_REASON_MAP:
        return RETURN_REASON_MAP[raw_s]
    low = raw_s.lower()
    if "incorrect" in low or "wrong" in low:
        return "تم إرسال منتج خاطئ"
    if "small" in low:
        return "المقاس صغير جداً"
    if "big" in low or "large" in low:
        return "المقاس كبير جداً"
    if "defect" in low or "broken" in low or "damage" in low:
        return "منتج تالف أو به عيب"
    if "mind" in low:
        return "تغيير رأي العميل"
    if "original" in low or "authentic" in low:
        return "شك العميل في أصالة المنتج"
    if "compensation" in low:
        return "تعويض شحن / تالف"
    return raw_s


def fetch_all_orders(seller_id: str, headers: dict, days_back: int = 220):
    now_ms = int(time.time() * 1000)
    chunk_ms = 14 * 24 * 3600 * 1000
    start_limit = now_ms - days_back * 24 * 3600 * 1000
    seen = {}

    end_ms = now_ms
    while end_ms > start_limit:
        start_ms = max(start_limit, end_ms - chunk_ms)
        page = 0
        while True:
            url = (
                f"https://apigw.trendyol.com/integration/order/sellers/{seller_id}/orders"
                f"?startDate={start_ms}&endDate={end_ms}&size=200&page={page}"
            )
            data = api_get(url, headers)
            if not data:
                break
            content = data.get("content") or []
            for o in content:
                key = str(o.get("orderNumber") or o.get("id"))
                seen[key] = o
            total_pages = int(data.get("totalPages") or 1)
            page += 1
            if page >= total_pages or not content:
                break
        end_ms = start_ms
    return list(seen.values())


def fetch_all_claims(seller_id: str, headers: dict):
    claims = []
    page = 0
    while True:
        url = f"https://apigw.trendyol.com/integration/order/sellers/{seller_id}/claims?size=50&page={page}"
        data = api_get(url, headers)
        if not data:
            break
        content = data.get("content") or []
        claims.extend(content)
        total_pages = int(data.get("totalPages") or 1)
        page += 1
        if page >= total_pages or not content:
            break
    return claims


def main():
    seller_id = os.environ.get("TRENDYOL_SELLER_ID", "").strip()
    api_key = os.environ.get("TRENDYOL_API_KEY", "").strip()
    api_secret = os.environ.get("TRENDYOL_API_SECRET", "").strip()

    if not seller_id or not api_key or not api_secret:
        print("Missing TRENDYOL_SELLER_ID, TRENDYOL_API_KEY, or TRENDYOL_API_SECRET", file=sys.stderr)
        sys.exit(1)

    token = base64.b64encode(f"{api_key}:{api_secret}".encode("utf-8")).decode("utf-8")
    headers = {
        "Authorization": f"Basic {token}",
        "User-Agent": f"{seller_id} - SelfIntegration",
        "Accept": "application/json",
    }

    raw_orders = fetch_all_orders(seller_id, headers)
    raw_claims = fetch_all_claims(seller_id, headers)

    orders = []
    products_map = {}

    for o in raw_orders:
        order_ms = o.get("orderDate") or 0
        date_str, dt_str = fmt_ts(order_ms)
        status = o.get("status") or o.get("shipmentPackageStatus") or "Created"
        ship = o.get("shipmentAddress") or {}
        city = ship.get("city") or ""
        customer_first = (o.get("customerFirstName") or ship.get("firstName") or "عميل").strip()
        carrier = o.get("cargoProviderName") or ""

        lines = o.get("lines") or []
        items = []
        order_cancel_reason = ""
        order_cancelled_by = ""

        for line in lines:
            sku = (line.get("merchantSku") or line.get("barcode") or str(line.get("productCode") or "")).strip()
            name = (line.get("productName") or "منتج أوريفا").strip()
            qty = int(line.get("quantity") or 1)
            price = round(float(line.get("amount") or line.get("price") or 0), 2)
            color = line.get("productColor") or ""
            commission = line.get("commission") or 0
            category = line.get("productCategoryId") or "منتجات أوريفا"
            line_cancel_raw = line.get("cancelReason") or ""
            line_cancelled_by_raw = line.get("cancelledBy") or ""
            line_cancel_ar = translate_cancel_reason(line_cancel_raw)
            line_cancelled_by_ar = translate_cancelled_by(line_cancelled_by_raw)

            if line_cancel_ar and not order_cancel_reason:
                order_cancel_reason = line_cancel_ar
            if line_cancelled_by_ar and not order_cancelled_by:
                order_cancelled_by = line_cancelled_by_ar

            items.append({
                "sku": sku,
                "name": name,
                "qty": qty,
                "price": price,
                "color": color,
                "commission": commission,
                "cancelReason": line_cancel_ar,
                "cancelledBy": line_cancelled_by_ar,
            })

            p_key = sku or name
            if p_key not in products_map:
                products_map[p_key] = {
                    "sku": sku or "ORIVA",
                    "name": name,
                    "category": str(category) if not isinstance(category, int) else "أوريفا",
                    "price": price,
                    "soldUnits": 0,
                    "cancelledUnits": 0,
                    "returnedUnits": 0,
                    "revenue": 0.0,
                }
            if status == "Cancelled":
                products_map[p_key]["cancelledUnits"] += qty
            else:
                products_map[p_key]["soldUnits"] += qty
                products_map[p_key]["revenue"] = round(products_map[p_key]["revenue"] + price * qty, 2)

        orders.append({
            "id": str(o.get("orderNumber") or o.get("id")),
            "orderMs": order_ms,
            "date": date_str,
            "datetime": dt_str,
            "customer": customer_first,
            "city": city,
            "status": status,
            "total": round(float(o.get("totalPrice") or 0), 2),
            "gross": round(float(o.get("grossAmount") or o.get("totalPrice") or 0), 2),
            "discount": round(float(o.get("totalDiscount") or 0), 2),
            "carrier": carrier,
            "cancelReason": order_cancel_reason,
            "cancelledBy": order_cancelled_by,
            "items": items,
        })

    orders.sort(key=lambda x: x["orderMs"], reverse=True)

    claims = []
    for c in raw_claims:
        claim_ms = c.get("claimDate") or 0
        date_str, dt_str = fmt_ts(claim_ms)
        customer_first = (c.get("customerFirstName") or "عميل").strip()
        carrier = c.get("cargoProviderName") or ""
        order_id = str(c.get("orderNumber") or "")

        for item in c.get("items") or []:
            oline = item.get("orderLine") or {}
            sku = (oline.get("merchantSku") or oline.get("barcode") or "").strip()
            product_name = (oline.get("productName") or "منتج أوريفا").strip()
            amount = round(float(oline.get("price") or 0), 2)
            cat_name = oline.get("productCategory") or "أوريفا"

            for ci in item.get("claimItems") or [{}]:
                reason_obj = ci.get("customerClaimItemReason") or ci.get("trendyolClaimItemReason") or {}
                reason_raw = (reason_obj.get("name") or "").strip()
                reason_ar = translate_return_reason(reason_raw)
                note = (ci.get("customerNote") or "").strip()
                st_obj = ci.get("claimItemStatus") or {}
                st_name = st_obj.get("name") or "Created"

                claims.append({
                    "id": str(ci.get("id") or c.get("id")),
                    "orderId": order_id,
                    "claimMs": claim_ms,
                    "date": date_str,
                    "datetime": dt_str,
                    "customer": customer_first,
                    "product": product_name,
                    "sku": sku,
                    "amount": amount,
                    "reasonRaw": reason_raw,
                    "reasonAr": reason_ar,
                    "customerNote": note,
                    "status": st_name,
                    "carrier": carrier,
                })

                p_key = sku or product_name
                if p_key not in products_map:
                    products_map[p_key] = {
                        "sku": sku or "ORIVA",
                        "name": product_name,
                        "category": str(cat_name),
                        "price": amount,
                        "soldUnits": 0,
                        "cancelledUnits": 0,
                        "returnedUnits": 0,
                        "revenue": 0.0,
                    }
                elif cat_name and products_map[p_key]["category"] == "أوريفا":
                    products_map[p_key]["category"] = str(cat_name)
                if st_name != "Cancelled":
                    products_map[p_key]["returnedUnits"] += 1

    claims.sort(key=lambda x: x["claimMs"], reverse=True)
    products = sorted(products_map.values(), key=lambda p: (p["revenue"], p["soldUnits"]), reverse=True)

    payload = {
        "storeName": "أوريفا",
        "storeNameEn": "Oriva",
        "sellerId": seller_id,
        "currency": "SAR",
        "syncedAt": datetime.now(RIYADH_TZ).strftime("%Y-%m-%d %H:%M"),
        "orders": orders,
        "claims": claims,
        "products": products,
    }

    os.makedirs("data", exist_ok=True)
    with open("data/store-data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

    print(f"Synced {len(orders)} orders, {len(claims)} claims, {len(products)} products at {payload['syncedAt']}")


if __name__ == "__main__":
    main()
