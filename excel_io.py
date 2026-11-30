from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import openpyxl
from openpyxl.styles import Font, PatternFill
from models import (
    CapitalEntry,
    IngredientCategory,
    Product,
    Purchase,
    PurchaseItem,
    Sale,
    compute_sale_total,
    db,
)


def _to_date(val):
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%m/%d/%Y"):
            try:
                return datetime.strptime(val.strip(), fmt).date()
            except ValueError:
                continue
    return date.today()


def _to_decimal(val):
    if val is None or str(val).strip() == "":
        return Decimal("0.00")
    try:
        cleaned = str(val).replace("₹", "").replace(",", "").strip()
        return Decimal(cleaned)
    except InvalidOperation:
        return Decimal("0.00")


def _norm(text):
    return " ".join(str(text or "").strip().lower().split())


def _month_bounds(month_str):
    try:
        year, month = map(int, month_str.split("-"))
        start = date(year, month, 1)
        end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        return start, end
    except Exception:
        return None, None


def import_workbook_into_db(file_storage):
    wb = openpyxl.load_workbook(file_storage, data_only=True)
    sheet_map = {name.strip().upper(): wb[name] for name in wb.sheetnames}

    sales_added = 0
    purchases_added = 0

    # --- 1. Import SALES sheet ---
    if "SALES" in sheet_map:
        ws = sheet_map["SALES"]
        rows = list(ws.iter_rows(values_only=True))
        if rows:
            headers = [_norm(h) for h in rows[0]]
            products = {p.name.lower(): p for p in Product.query.all()}
            default_product = products.get("golpapdi") or next(iter(products.values()), None)

            def find_col(keywords):
                for idx, h in enumerate(headers):
                    if any(k in h for k in keywords):
                        return idx
                return None

            c_date = find_col(["date"])
            c_name = find_col(["name", "customer"])
            c_prod = find_col(["product", "item", "sweet"])
            c_qty = find_col(["qty", "quantity", "kg", "weight"])
            c_amt = find_col(["amount", "total", "price"])
            c_del = find_col(["deliver", "status"])
            c_mode = find_col(["mode", "mop"])
            c_paid = find_col(["paid", "payment status"])

            for row in rows[1:]:
                if not any(row):
                    continue
                cust = str(row[c_name]).strip() if c_name is not None and row[c_name] else ""
                if not cust or _norm(cust) in ("total", "grand total"):
                    continue

                qty = _to_decimal(row[c_qty]) if c_qty is not None else Decimal("0")
                if qty <= Decimal("0"):
                    continue

                prod_text = _norm(row[c_prod]) if c_prod is not None and row[c_prod] else ""
                product = default_product
                for pname, pobj in products.items():
                    if prod_text and (prod_text in pname or pname in prod_text):
                        product = pobj
                        break
                if not product:
                    continue

                calc_rate, calc_total = compute_sale_total(product, qty)
                sheet_amt = _to_decimal(row[c_amt]) if c_amt is not None else Decimal("0")
                final_total = sheet_amt if sheet_amt > Decimal("0") else calc_total

                del_raw = _norm(row[c_del]) if c_del is not None and row[c_del] else ""
                delivery_status = "DONE" if del_raw in ("done", "delivered", "yes", "true") else "PENDING"

                mode_raw = _norm(row[c_mode]) if c_mode is not None and row[c_mode] else ""
                payment_mode = "CASH" if "cash" in mode_raw else "ONLINE"

                paid_raw = _norm(row[c_paid]) if c_paid is not None and row[c_paid] else ""
                is_paid = paid_raw in ("true", "yes", "paid", "done", "1")

                db.session.add(
                    Sale(
                        sale_date=_to_date(row[c_date]) if c_date is not None else date.today(),
                        customer_name=cust,
                        product_id=product.id,
                        quantity_kg=qty,
                        rate_per_kg=calc_rate,
                        discount=Decimal("0.00"),
                        total_amount=final_total,
                        delivery_status=delivery_status,
                        payment_mode=payment_mode,
                        is_paid=is_paid,
                        notes="Imported from Excel",
                    )
                )
                sales_added += 1

    # --- 2. Import PURCHASE sheet (unpivots wide ingredient columns) ---
    if "PURCHASE" in sheet_map:
        ws = sheet_map["PURCHASE"]
        rows = list(ws.iter_rows(values_only=True))
        if rows:
            raw_headers = [str(h or "").strip() for h in rows[0]]
            norm_headers = [_norm(h) for h in raw_headers]

            skip_cols = set()
            c_date = next((i for i, h in enumerate(norm_headers) if "date" in h), None)
            c_paid_by = next((i for i, h in enumerate(norm_headers) if "paid by" in h or "payer" in h), None)
            for i, h in enumerate(norm_headers):
                if i in (c_date, c_paid_by) or h == "" or any(k in h for k in ("total", "sr", "no.", "note", "remark")):
                    skip_cols.add(i)

            cat_cache = {c.name.lower(): c for c in IngredientCategory.query.all()}

            for row in rows[1:]:
                if not any(row):
                    continue
                first_cell = _norm(row[0])
                if first_cell in ("total", "grand total"):
                    continue

                items = []
                row_total = Decimal("0.00")

                for idx, val in enumerate(row):
                    if idx in skip_cols or idx >= len(raw_headers):
                        continue
                    amt = _to_decimal(val)
                    if amt <= Decimal("0.00"):
                        continue

                    col_name = raw_headers[idx]
                    cat = cat_cache.get(col_name.lower())
                    if not cat:
                        cat = next((c for k, c in cat_cache.items() if col_name.lower() in k), None)
                    if not cat:
                        cat = IngredientCategory(name=col_name)
                        db.session.add(cat)
                        db.session.flush()
                        cat_cache[col_name.lower()] = cat

                    items.append(PurchaseItem(category_id=cat.id, quantity="", amount=amt))
                    row_total += amt

                if not items:
                    continue

                payer = (
                    str(row[c_paid_by]).strip().upper()
                    if c_paid_by is not None and row[c_paid_by]
                    else "ACCOUNT"
                )
                db.session.add(
                    Purchase(
                        purchase_date=_to_date(row[c_date]) if c_date is not None else date.today(),
                        paid_by=payer,
                        total_amount=row_total,
                        notes="Imported from Excel",
                        items=items,
                    )
                )
                purchases_added += 1

    db.session.commit()
    return {"sales": sales_added, "purchases": purchases_added}


def build_export_workbook(month_str=None):
    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="5C1A1B", end_color="5C1A1B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    def style_header(ws, cols):
        ws.append(cols)
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font

    start_d, end_d = _month_bounds(month_str) if month_str else (None, None)

    sales_q = Sale.query.order_by(Sale.sale_date.asc(), Sale.id.asc())
    purchases_q = Purchase.query.order_by(Purchase.purchase_date.asc(), Purchase.id.asc())
    capital_q = CapitalEntry.query.order_by(CapitalEntry.entry_date.asc(), CapitalEntry.id.asc())

    if start_d and end_d:
        sales_q = sales_q.filter(Sale.sale_date >= start_d, Sale.sale_date < end_d)
        purchases_q = purchases_q.filter(Purchase.purchase_date >= start_d, Purchase.purchase_date < end_d)
        capital_q = capital_q.filter(CapitalEntry.entry_date >= start_d, CapitalEntry.entry_date < end_d)

    all_sales = sales_q.all()
    valid_sales = [s for s in all_sales if s.delivery_status != "CANCELLED"]
    all_purchases = purchases_q.all()
    all_capital = capital_q.all()

    # --- Sheet 1: OVERALL ---
    ws_over = wb.active
    ws_over.title = "OVERALL"
    style_header(ws_over, ["Metric", f"Amount ({month_str or 'All-Time'})"])

    billed = sum((Decimal(str(s.total_amount)) for s in valid_sales), Decimal("0.00"))
    collected = sum((Decimal(str(s.total_amount)) for s in valid_sales if s.is_paid), Decimal("0.00"))
    total_kg = sum((Decimal(str(s.quantity_kg)) for s in valid_sales), Decimal("0.000"))
    purchases_total = sum((Decimal(str(p.total_amount)) for p in all_purchases), Decimal("0.00"))
    capital_in = sum(
        (Decimal(str(c.amount)) for c in all_capital if c.entry_type in ("INITIAL_CAPITAL", "INJECTION")),
        Decimal("0.00"),
    )
    reimb = sum((Decimal(str(c.amount)) for c in all_capital if c.entry_type == "REIMBURSEMENT"), Decimal("0.00"))
    drawings = sum((Decimal(str(c.amount)) for c in all_capital if c.entry_type == "DRAWING"), Decimal("0.00"))
    acct_purchases = sum(
        (Decimal(str(p.total_amount)) for p in all_purchases if p.paid_by == "ACCOUNT"),
        Decimal("0.00"),
    )

    summary_rows = [
        ("Total Valid Orders", len(valid_sales)),
        ("Total Weight Sold (kg)", float(total_kg)),
        ("Total Billed Sales (INR)", float(billed)),
        ("Collected Sales (INR)", float(collected)),
        ("Pending Receivables (INR)", float(billed - collected)),
        ("Total Purchases (INR)", float(purchases_total)),
        ("Net Profit - Accrual (INR)", float(billed - purchases_total)),
        ("Net Profit - Cash (INR)", float(collected - purchases_total)),
    ]
    if not month_str:
        summary_rows.append(("Capital & Injections (INR)", float(capital_in)))
        summary_rows.append(
            ("Account Cash Balance (INR)", float(capital_in + collected - acct_purchases - reimb - drawings))
        )

    for label, value in summary_rows:
        ws_over.append([label, value])

    # --- Sheet 2: MONTH_WISE (All-Time Exports) ---
    if not month_str:
        ws_m = wb.create_sheet("MONTH_WISE")
        style_header(
            ws_m,
            [
                "Month",
                "Orders",
                "Qty (kg)",
                "Billed Sales",
                "Collected",
                "Pending",
                "Purchases",
                "Net Profit (Accrual)",
                "Net Profit (Cash)",
            ],
        )
        buckets = defaultdict(
            lambda: {
                "orders": 0,
                "kg": Decimal("0"),
                "billed": Decimal("0"),
                "collected": Decimal("0"),
                "purchases": Decimal("0"),
            }
        )
        for s in valid_sales:
            mk = s.sale_date.strftime("%Y-%m")
            buckets[mk]["orders"] += 1
            buckets[mk]["kg"] += Decimal(str(s.quantity_kg))
            buckets[mk]["billed"] += Decimal(str(s.total_amount))
            if s.is_paid:
                buckets[mk]["collected"] += Decimal(str(s.total_amount))
        for p in all_purchases:
            mk = p.purchase_date.strftime("%Y-%m")
            buckets[mk]["purchases"] += Decimal(str(p.total_amount))

        for mk in sorted(buckets.keys()):
            b = buckets[mk]
            ws_m.append([
                mk,
                b["orders"],
                float(b["kg"]),
                float(b["billed"]),
                float(b["collected"]),
                float(b["billed"] - b["collected"]),
                float(b["purchases"]),
                float(b["billed"] - b["purchases"]),
                float(b["collected"] - b["purchases"]),
            ])

    # --- Sheet 3: SALES ---
    ws_sales = wb.create_sheet("SALES")
    style_header(
        ws_sales,
        ["Date", "Customer", "Product", "Qty (kg)", "Rate/kg", "Discount", "Total", "Delivery", "Mode", "Paid", "Notes"],
    )
    for s in all_sales:
        ws_sales.append([
            s.sale_date.strftime("%d-%m-%Y"),
            s.customer_name,
            s.product.name if s.product else "",
            float(s.quantity_kg),
            float(s.rate_per_kg),
            float(s.discount),
            float(s.total_amount),
            s.delivery_status,
            s.payment_mode,
            "PAID" if s.is_paid else "UNPAID",
            s.notes or "",
        ])

    # --- Sheet 4: PURCHASE ---
    ws_pur = wb.create_sheet("PURCHASE")
    style_header(ws_pur, ["Date", "Paid By", "Category", "Quantity", "Amount", "Notes"])
    for p in all_purchases:
        for item in p.items:
            ws_pur.append([
                p.purchase_date.strftime("%d-%m-%Y"),
                p.paid_by,
                item.category.name if item.category else "",
                item.quantity or "",
                float(item.amount),
                p.notes or "",
            ])

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output