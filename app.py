import os
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import wraps
from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import (
    LoginManager,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import func
from werkzeug.security import generate_password_hash
from models import (
    CapitalEntry,
    IngredientCategory,
    PasswordRequest,
    Product,
    Purchase,
    PurchaseItem,
    Sale,
    User,
    compute_sale_total,
    db,
    utc_now,
)

load_dotenv()

raw_db_url = os.getenv("DATABASE_URL") or os.getenv("DATABASE_URI") or "sqlite:///fakhri_bites.db"
if raw_db_url.startswith("postgres://"):
    raw_db_url = raw_db_url.replace("postgres://", "postgresql://", 1)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["SQLALCHEMY_DATABASE_URI"] = raw_db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}

db.init_app(app)
csrf = CSRFProtect(app)

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message_category = "warning"

PAYMENT_SOURCES = ["ACCOUNT", "ZAHABIYA", "HATIM"]
PARTNERS = ["ZAHABIYA", "HATIM"]


@login_manager.user_loader
def load_user(user_id):
    try:
        user = db.session.get(User, int(user_id))
        if user and user.is_active:
            return user
    except (TypeError, ValueError):
        return None
    return None


def admin_required(view_func):
    @wraps(view_func)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            flash("Admin access is required for this section.", "danger")
            return redirect(url_for("dashboard"))
        return view_func(*args, **kwargs)
    return wrapped


@app.context_processor
def inject_globals():
    pending_count = 0
    if current_user.is_authenticated and current_user.is_admin:
        pending_count = PasswordRequest.query.filter_by(status="PENDING").count()
    return {"pending_pwd_requests_count": pending_count}


# --- Jinja Template Filters ---

@app.template_filter("inr")
def format_inr(value):
    try:
        amount = Decimal(str(value or "0.00"))
    except InvalidOperation:
        amount = Decimal("0.00")
    sign = "-" if amount < 0 else ""
    return f"{sign}₹{abs(amount):,.2f}"


@app.template_filter("indate")
def format_indate(value):
    if not value:
        return ""
    return value.strftime("%d-%m-%Y")


@app.template_filter("monthlabel")
def format_monthlabel(month_str):
    if not month_str:
        return "All-Time"
    try:
        return datetime.strptime(month_str, "%Y-%m").strftime("%b %Y")
    except ValueError:
        return month_str


# --- Helpers ---

def parse_date(value, fallback=None):
    if not value:
        return fallback or date.today()
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return fallback or date.today()


def parse_decimal(value, default="0.00"):
    if value is None or str(value).strip() == "":
        return Decimal(default)
    try:
        return Decimal(str(value).strip())
    except InvalidOperation:
        return Decimal(default)


def dsum(values):
    return sum((Decimal(str(v)) for v in values if v is not None), Decimal("0.00"))


def month_bounds(month_str):
    """Convert 'YYYY-MM' into (first_day, next_month_first_day)."""
    try:
        year, month = map(int, month_str.split("-"))
        start = date(year, month, 1)
        end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        return start, end
    except Exception:
        return None, None


# --- Authentication ---

@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter(func.lower(User.username) == username).first()

        if user and user.is_active and user.check_password(password):
            login_user(user)
            flash(f"Welcome, {user.username.title()}!", "success")
            next_url = request.args.get("next")
            return redirect(next_url or url_for("dashboard"))
        flash("Invalid username or password.", "danger")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


# --- User Account Security (Change Password / Request Approval) ---

@app.route("/account", methods=["GET"])
@login_required
def account():
    my_requests = (
        PasswordRequest.query.filter_by(user_id=current_user.id)
        .order_by(PasswordRequest.requested_at.desc())
        .limit(10)
        .all()
    )
    return render_template("account.html", my_requests=my_requests)


@app.route("/account/change-password", methods=["POST"])
@login_required
def change_own_password():
    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not current_user.check_password(current_password):
        flash("Previous password is incorrect.", "danger")
        return redirect(url_for("account"))

    if len(new_password) < 4:
        flash("New password must be at least 4 characters long.", "danger")
        return redirect(url_for("account"))

    if new_password != confirm_password:
        flash("New password and confirmation do not match.", "danger")
        return redirect(url_for("account"))

    current_user.set_password(new_password)
    db.session.commit()
    flash("Password updated successfully.", "success")
    return redirect(url_for("account"))


@app.route("/account/request-password", methods=["POST"])
@login_required
def request_password_change():
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")
    note = request.form.get("note", "").strip()

    if len(new_password) < 4:
        flash("New password must be at least 4 characters long.", "danger")
        return redirect(url_for("account"))

    if new_password != confirm_password:
        flash("New password and confirmation do not match.", "danger")
        return redirect(url_for("account"))

    # Replace any existing pending request for this user so only the latest stays pending
    old_pending = PasswordRequest.query.filter_by(user_id=current_user.id, status="PENDING").all()
    for req in old_pending:
        req.status = "REJECTED"
        req.reviewed_at = utc_now()

    db.session.add(
        PasswordRequest(
            user_id=current_user.id,
            new_password_hash=generate_password_hash(new_password),
            status="PENDING",
            note=note or "Requested password reset",
        )
    )
    db.session.commit()
    flash("Password change request sent to Admin for approval.", "info")
    return redirect(url_for("account"))


# --- Admin User & Approval Management ---

@app.route("/users", methods=["GET"])
@admin_required
def manage_users():
    all_users = User.query.order_by(User.role.asc(), func.lower(User.username).asc()).all()
    pending_requests = (
        PasswordRequest.query.filter_by(status="PENDING")
        .order_by(PasswordRequest.requested_at.desc())
        .all()
    )
    recent_requests = (
        PasswordRequest.query.filter(PasswordRequest.status != "PENDING")
        .order_by(PasswordRequest.reviewed_at.desc())
        .limit(10)
        .all()
    )
    return render_template(
        "users.html",
        users=all_users,
        pending_requests=pending_requests,
        recent_requests=recent_requests,
    )


@app.route("/users/add", methods=["POST"])
@admin_required
def add_user():
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    role = request.form.get("role", "user").strip().lower()

    if not username or len(username) < 2:
        flash("Username must be at least 2 characters.", "danger")
        return redirect(url_for("manage_users"))

    if len(password) < 4:
        flash("Password must be at least 4 characters.", "danger")
        return redirect(url_for("manage_users"))

    if role not in ("admin", "user"):
        role = "user"

    exists = User.query.filter(func.lower(User.username) == username).first()
    if exists:
        flash(f"Username '{username}' already exists.", "warning")
        return redirect(url_for("manage_users"))

    new_user = User(username=username, role=role, is_active=True)
    new_user.set_password(password)
    db.session.add(new_user)
    db.session.commit()
    flash(f"Created {role} account '{username}'.", "success")
    return redirect(url_for("manage_users"))


@app.route("/users/<int:user_id>/edit", methods=["POST"])
@admin_required
def edit_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        flash("User not found.", "danger")
        return redirect(url_for("manage_users"))

    new_username = request.form.get("username", "").strip().lower()
    new_password = request.form.get("password", "")
    new_role = request.form.get("role", user.role).strip().lower()

    if not new_username or len(new_username) < 2:
        flash("Username must be at least 2 characters.", "danger")
        return redirect(url_for("manage_users"))

    duplicate = (
        User.query.filter(func.lower(User.username) == new_username, User.id != user.id).first()
    )
    if duplicate:
        flash(f"Username '{new_username}' is already taken.", "danger")
        return redirect(url_for("manage_users"))

    if new_password and len(new_password) < 4:
        flash("New password must be at least 4 characters (or leave blank to keep current).", "danger")
        return redirect(url_for("manage_users"))

    # Prevent admin from accidentally demoting themselves and losing access
    if user.id == current_user.id and new_role != "admin":
        flash("You cannot remove admin role from your own active account.", "warning")
        new_role = "admin"

    user.username = new_username
    if new_role in ("admin", "user"):
        user.role = new_role
    if new_password:
        user.set_password(new_password)

    db.session.commit()
    flash(f"Updated credentials for '{user.username}'.", "success")
    return redirect(url_for("manage_users"))


@app.route("/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def delete_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        flash("User not found.", "danger")
        return redirect(url_for("manage_users"))

    if user.id == current_user.id:
        flash("You cannot delete your own logged-in account.", "danger")
        return redirect(url_for("manage_users"))

    db.session.delete(user)
    db.session.commit()
    flash(f"Deleted account '{user.username}'.", "info")
    return redirect(url_for("manage_users"))


@app.route("/users/requests/<int:req_id>/<action>", methods=["POST"])
@admin_required
def review_password_request(req_id, action):
    req = db.session.get(PasswordRequest, req_id)
    if not req or req.status != "PENDING":
        flash("Password request not found or already reviewed.", "warning")
        return redirect(url_for("manage_users"))

    if action == "approve":
        req.user.password_hash = req.new_password_hash
        req.status = "APPROVED"
        req.reviewed_at = utc_now()
        db.session.commit()
        flash(f"Approved password change for '{req.user.username}'.", "success")
    elif action == "reject":
        req.status = "REJECTED"
        req.reviewed_at = utc_now()
        db.session.commit()
        flash(f"Rejected password request for '{req.user.username}'.", "info")

    return redirect(url_for("manage_users"))


# --- Overall & Month-Wise Dashboard ---

@app.route("/")
@login_required
def dashboard():
    selected_month = request.args.get("month", "").strip()
    start_date, end_date = month_bounds(selected_month) if selected_month else (None, None)

    sales_q = Sale.query.filter(Sale.delivery_status != "CANCELLED")
    purchases_q = Purchase.query
    capital_q = CapitalEntry.query

    if start_date and end_date:
        sales_q = sales_q.filter(Sale.sale_date >= start_date, Sale.sale_date < end_date)
        purchases_q = purchases_q.filter(Purchase.purchase_date >= start_date, Purchase.purchase_date < end_date)
        capital_q = capital_q.filter(CapitalEntry.entry_date >= start_date, CapitalEntry.entry_date < end_date)

    period_sales = sales_q.order_by(Sale.sale_date.desc(), Sale.id.desc()).all()
    period_purchases = purchases_q.order_by(Purchase.purchase_date.desc(), Purchase.id.desc()).all()
    period_capital = capital_q.order_by(CapitalEntry.entry_date.desc(), CapitalEntry.id.desc()).all()

    # Period KPIs
    period_orders_count = len(period_sales)
    period_total_kg = dsum(s.quantity_kg for s in period_sales)
    billed_sales = dsum(s.total_amount for s in period_sales)
    collected_sales = dsum(s.total_amount for s in period_sales if s.is_paid)
    pending_receivables = billed_sales - collected_sales
    total_purchases = dsum(p.total_amount for p in period_purchases)
    net_profit_accrual = billed_sales - total_purchases
    net_profit_cash = collected_sales - total_purchases
    profit_margin = (
        round((net_profit_accrual / billed_sales) * Decimal("100"), 1)
        if billed_sales > Decimal("0")
        else Decimal("0.0")
    )

    # Cumulative All-Time Data
    all_valid_sales = Sale.query.filter(Sale.delivery_status != "CANCELLED").all()
    all_purchases = Purchase.query.all()
    all_capital = CapitalEntry.query.order_by(CapitalEntry.entry_date.desc(), CapitalEntry.id.desc()).all()

    total_collected_all = dsum(s.total_amount for s in all_valid_sales if s.is_paid)
    initial_and_injections = dsum(
        c.amount for c in all_capital if c.entry_type in ("INITIAL_CAPITAL", "INJECTION")
    )
    total_reimbursements = dsum(c.amount for c in all_capital if c.entry_type == "REIMBURSEMENT")
    total_drawings = dsum(c.amount for c in all_capital if c.entry_type == "DRAWING")
    account_purchases = dsum(p.total_amount for p in all_purchases if p.paid_by == "ACCOUNT")

    account_cash_balance = (
        initial_and_injections
        + total_collected_all
        - account_purchases
        - total_reimbursements
        - total_drawings
    )

    # Partner Settlement Ledger
    partner_summary = []
    for partner in PARTNERS:
        period_spent = dsum(p.total_amount for p in period_purchases if p.paid_by == partner)
        spent_all = dsum(p.total_amount for p in all_purchases if p.paid_by == partner)
        reimbursed_all = dsum(
            c.amount for c in all_capital if c.entry_type == "REIMBURSEMENT" and c.partner_name == partner
        )
        partner_summary.append(
            {
                "name": partner,
                "period_spent": period_spent,
                "spent": spent_all,
                "reimbursed": reimbursed_all,
                "balance_owed": spent_all - reimbursed_all,
            }
        )

    # Product Performance & Payment Mode Split
    product_stats = defaultdict(lambda: {"orders": 0, "kg": Decimal("0.000"), "revenue": Decimal("0.00")})
    payment_modes = defaultdict(lambda: Decimal("0.00"))
    for s in period_sales:
        pname = s.product.name if s.product else "Unknown"
        product_stats[pname]["orders"] += 1
        product_stats[pname]["kg"] += Decimal(str(s.quantity_kg))
        product_stats[pname]["revenue"] += Decimal(str(s.total_amount))
        if s.is_paid:
            payment_modes[s.payment_mode] += Decimal(str(s.total_amount))

    # Month-Wise Breakdown Table
    month_buckets = defaultdict(
        lambda: {
            "orders": 0,
            "kg": Decimal("0.000"),
            "billed": Decimal("0.00"),
            "collected": Decimal("0.00"),
            "purchases": Decimal("0.00"),
        }
    )

    for s in all_valid_sales:
        mk = s.sale_date.strftime("%Y-%m")
        month_buckets[mk]["orders"] += 1
        month_buckets[mk]["kg"] += Decimal(str(s.quantity_kg))
        month_buckets[mk]["billed"] += Decimal(str(s.total_amount))
        if s.is_paid:
            month_buckets[mk]["collected"] += Decimal(str(s.total_amount))

    for p in all_purchases:
        mk = p.purchase_date.strftime("%Y-%m")
        month_buckets[mk]["purchases"] += Decimal(str(p.total_amount))

    all_months_asc = sorted(month_buckets.keys())
    available_months = list(reversed(all_months_asc))

    monthly_breakdown = []
    grand_totals = {
        "orders": 0,
        "kg": Decimal("0.000"),
        "billed": Decimal("0.00"),
        "collected": Decimal("0.00"),
        "pending": Decimal("0.00"),
        "purchases": Decimal("0.00"),
        "profit_accrual": Decimal("0.00"),
        "profit_cash": Decimal("0.00"),
    }

    for mk in available_months:
        b = month_buckets[mk]
        pending = b["billed"] - b["collected"]
        profit_accrual = b["billed"] - b["purchases"]
        profit_cash = b["collected"] - b["purchases"]
        margin = (
            round((profit_accrual / b["billed"]) * Decimal("100"), 1)
            if b["billed"] > Decimal("0")
            else Decimal("0.0")
        )
        monthly_breakdown.append(
            {
                "month": mk,
                "label": format_monthlabel(mk),
                "orders": b["orders"],
                "kg": b["kg"],
                "billed": b["billed"],
                "collected": b["collected"],
                "pending": pending,
                "purchases": b["purchases"],
                "profit_accrual": profit_accrual,
                "profit_cash": profit_cash,
                "margin": margin,
            }
        )
        grand_totals["orders"] += b["orders"]
        grand_totals["kg"] += b["kg"]
        grand_totals["billed"] += b["billed"]
        grand_totals["collected"] += b["collected"]
        grand_totals["pending"] += pending
        grand_totals["purchases"] += b["purchases"]
        grand_totals["profit_accrual"] += profit_accrual
        grand_totals["profit_cash"] += profit_cash

    # Chart 1: Monthly Sales vs Purchases (Chronological)
    chart_months = [format_monthlabel(m) for m in all_months_asc]
    chart_sales_data = [float(month_buckets[m]["billed"]) for m in all_months_asc]
    chart_purchases_data = [float(month_buckets[m]["purchases"]) for m in all_months_asc]

    # Chart 2: Ingredient Spend Breakdown (Selected Period)
    ingredient_totals = defaultdict(lambda: Decimal("0.00"))
    for p in period_purchases:
        for item in p.items:
            cname = item.category.name if item.category else "Other"
            ingredient_totals[cname] += Decimal(str(item.amount))

    sorted_ingredients = sorted(ingredient_totals.items(), key=lambda x: x[1], reverse=True)
    chart_ing_labels = [k for k, _ in sorted_ingredients]
    chart_ing_values = [float(v) for _, v in sorted_ingredients]

    return render_template(
        "dashboard.html",
        selected_month=selected_month,
        available_months=available_months,
        monthly_breakdown=monthly_breakdown,
        grand_totals=grand_totals,
        period_orders_count=period_orders_count,
        period_total_kg=period_total_kg,
        billed_sales=billed_sales,
        collected_sales=collected_sales,
        pending_receivables=pending_receivables,
        total_purchases=total_purchases,
        net_profit_accrual=net_profit_accrual,
        net_profit_cash=net_profit_cash,
        profit_margin=profit_margin,
        initial_and_injections=initial_and_injections,
        account_cash_balance=account_cash_balance,
        partner_summary=partner_summary,
        product_stats=dict(product_stats),
        payment_modes=dict(payment_modes),
        period_sales=period_sales,
        period_purchases=period_purchases,
        period_capital=period_capital,
        partners=PARTNERS,
        payment_sources=PAYMENT_SOURCES,
        chart_months=chart_months,
        chart_sales_data=chart_sales_data,
        chart_purchases_data=chart_purchases_data,
        chart_ing_labels=chart_ing_labels,
        chart_ing_values=chart_ing_values,
        today=date.today().isoformat(),
    )


# --- Sales Ledger ---

@app.route("/sales", methods=["GET", "POST"])
@login_required
def sales():
    if request.method == "POST":
        customer_name = " ".join(request.form.get("customer_name", "").split())
        product_id = request.form.get("product_id", type=int)
        qty_kg = parse_decimal(request.form.get("quantity_kg"), "0")
        custom_rate_raw = request.form.get("custom_rate", "").strip()
        discount = parse_decimal(request.form.get("discount"), "0.00")
        sale_date = parse_date(request.form.get("sale_date"))
        delivery_status = request.form.get("delivery_status", "PENDING")
        payment_mode = request.form.get("payment_mode", "ONLINE")
        is_paid = request.form.get("is_paid") == "on"
        notes = request.form.get("notes", "").strip()

        product = db.session.get(Product, product_id) if product_id else None

        if not customer_name or not product or qty_kg <= Decimal("0"):
            flash("Customer name, valid product, and quantity greater than 0 are required.", "danger")
            return redirect(url_for("sales"))

        custom_rate = parse_decimal(custom_rate_raw) if custom_rate_raw else None
        rate, total_amount = compute_sale_total(product, qty_kg, custom_rate=custom_rate, discount=discount)

        new_sale = Sale(
            sale_date=sale_date,
            customer_name=customer_name,
            product_id=product.id,
            quantity_kg=qty_kg,
            rate_per_kg=rate,
            discount=discount,
            total_amount=total_amount,
            delivery_status=delivery_status,
            payment_mode=payment_mode,
            is_paid=is_paid,
            notes=notes,
        )
        db.session.add(new_sale)
        db.session.commit()
        flash(f"Sale recorded for {customer_name} ({format_inr(total_amount)}).", "success")
        return redirect(url_for("sales"))

    status_filter = request.args.get("status", "all")
    search_q = request.args.get("q", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    product_filter = request.args.get("product_id", type=int)

    query = Sale.query
    if status_filter == "pending":
        query = query.filter(Sale.delivery_status == "PENDING")
    elif status_filter == "unpaid":
        query = query.filter(Sale.is_paid.is_(False), Sale.delivery_status != "CANCELLED")

    if search_q:
        query = query.filter(Sale.customer_name.ilike(f"%{search_q}%"))
    if date_from:
        query = query.filter(Sale.sale_date >= parse_date(date_from))
    if date_to:
        query = query.filter(Sale.sale_date <= parse_date(date_to))
    if product_filter:
        query = query.filter(Sale.product_id == product_filter)

    sales_list = query.order_by(Sale.sale_date.desc(), Sale.id.desc()).all()
    products = Product.query.filter_by(is_active=True).order_by(Product.name).all()

    past_customers = [
        row[0]
        for row in db.session.query(Sale.customer_name)
        .distinct()
        .order_by(func.lower(Sale.customer_name))
        .all()
    ]

    filtered_total = dsum(s.total_amount for s in sales_list if s.delivery_status != "CANCELLED")
    filtered_kg = dsum(s.quantity_kg for s in sales_list if s.delivery_status != "CANCELLED")

    return render_template(
        "sales.html",
        sales=sales_list,
        products=products,
        past_customers=past_customers,
        status_filter=status_filter,
        search_q=search_q,
        date_from=date_from,
        date_to=date_to,
        product_filter=product_filter,
        filtered_total=filtered_total,
        filtered_kg=filtered_kg,
        today=date.today().isoformat(),
    )


@app.route("/sales/<int:sale_id>/edit", methods=["POST"])
@login_required
def edit_sale(sale_id):
    sale = db.session.get(Sale, sale_id)
    if not sale:
        flash("Sale not found.", "danger")
        return redirect(url_for("sales"))

    customer_name = " ".join(request.form.get("customer_name", "").split())
    product_id = request.form.get("product_id", type=int)
    qty_kg = parse_decimal(request.form.get("quantity_kg"), "0")
    custom_rate_raw = request.form.get("custom_rate", "").strip()
    discount = parse_decimal(request.form.get("discount"), "0.00")
    sale_date = parse_date(request.form.get("sale_date"), fallback=sale.sale_date)
    delivery_status = request.form.get("delivery_status", sale.delivery_status)
    payment_mode = request.form.get("payment_mode", sale.payment_mode)
    is_paid = request.form.get("is_paid") == "on"
    notes = request.form.get("notes", "").strip()

    product = db.session.get(Product, product_id) if product_id else None

    if not customer_name or not product or qty_kg <= Decimal("0"):
        flash("Customer name, valid product, and quantity greater than 0 are required.", "danger")
        return redirect(request.referrer or url_for("sales"))

    custom_rate = parse_decimal(custom_rate_raw) if custom_rate_raw else None
    rate, total_amount = compute_sale_total(product, qty_kg, custom_rate=custom_rate, discount=discount)

    sale.sale_date = sale_date
    sale.customer_name = customer_name
    sale.product_id = product.id
    sale.quantity_kg = qty_kg
    sale.rate_per_kg = rate
    sale.discount = discount
    sale.total_amount = total_amount
    sale.delivery_status = delivery_status
    sale.payment_mode = payment_mode
    sale.is_paid = is_paid
    sale.notes = notes

    db.session.commit()
    flash(f"Updated sale for {customer_name} ({format_inr(total_amount)}).", "success")
    return redirect(request.referrer or url_for("sales"))


@app.route("/sales/<int:sale_id>/toggle", methods=["POST"])
@login_required
def toggle_sale(sale_id):
    sale = db.session.get(Sale, sale_id)
    if not sale:
        flash("Sale not found.", "danger")
        return redirect(url_for("sales"))

    field = request.form.get("field")
    if field == "is_paid":
        sale.is_paid = not sale.is_paid
    elif field == "delivery_status":
        cycle = {"PENDING": "DONE", "DONE": "CANCELLED", "CANCELLED": "PENDING"}
        sale.delivery_status = cycle.get(sale.delivery_status, "PENDING")
    elif field == "payment_mode":
        sale.payment_mode = "CASH" if sale.payment_mode == "ONLINE" else "ONLINE"

    db.session.commit()
    return redirect(request.referrer or url_for("sales"))


@app.route("/sales/<int:sale_id>/delete", methods=["POST"])
@login_required
def delete_sale(sale_id):
    sale = db.session.get(Sale, sale_id)
    if sale:
        db.session.delete(sale)
        db.session.commit()
        flash("Sale deleted.", "info")
    return redirect(request.referrer or url_for("sales"))


# --- Purchases Ledger ---

@app.route("/purchases", methods=["GET", "POST"])
@login_required
def purchases():
    if request.method == "POST":
        purchase_date = parse_date(request.form.get("purchase_date"))
        paid_by = request.form.get("paid_by", "ACCOUNT").strip().upper()
        notes = request.form.get("notes", "").strip()

        cat_ids = request.form.getlist("category_id[]")
        quantities = request.form.getlist("quantity[]")
        amounts = request.form.getlist("amount[]")

        valid_items = []
        total_amount = Decimal("0.00")

        for cid, qty, amt in zip(cat_ids, quantities, amounts):
            amount_dec = parse_decimal(amt, "0.00")
            if cid and amount_dec > Decimal("0.00"):
                valid_items.append(
                    PurchaseItem(
                        category_id=int(cid),
                        quantity=qty.strip(),
                        amount=amount_dec,
                    )
                )
                total_amount += amount_dec

        if not valid_items:
            flash("Add at least one ingredient with an amount greater than 0.", "danger")
            return redirect(url_for("purchases"))

        new_purchase = Purchase(
            purchase_date=purchase_date,
            paid_by=paid_by,
            total_amount=total_amount,
            notes=notes,
            items=valid_items,
        )
        db.session.add(new_purchase)
        db.session.commit()
        flash(f"Purchase saved ({format_inr(total_amount)} paid by {paid_by}).", "success")
        return redirect(url_for("purchases"))

    paid_by_filter = request.args.get("paid_by", "").strip()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()

    query = Purchase.query
    if paid_by_filter:
        query = query.filter(Purchase.paid_by == paid_by_filter)
    if date_from:
        query = query.filter(Purchase.purchase_date >= parse_date(date_from))
    if date_to:
        query = query.filter(Purchase.purchase_date <= parse_date(date_to))

    purchases_list = query.order_by(Purchase.purchase_date.desc(), Purchase.id.desc()).all()
    categories = IngredientCategory.query.order_by(IngredientCategory.name).all()
    filtered_total = dsum(p.total_amount for p in purchases_list)

    return render_template(
        "purchases.html",
        purchases=purchases_list,
        categories=categories,
        payment_sources=PAYMENT_SOURCES,
        paid_by_filter=paid_by_filter,
        date_from=date_from,
        date_to=date_to,
        filtered_total=filtered_total,
        today=date.today().isoformat(),
    )


@app.route("/purchases/<int:purchase_id>/edit", methods=["POST"])
@login_required
def edit_purchase(purchase_id):
    purchase = db.session.get(Purchase, purchase_id)
    if not purchase:
        flash("Purchase not found.", "danger")
        return redirect(url_for("purchases"))

    purchase_date = parse_date(request.form.get("purchase_date"), fallback=purchase.purchase_date)
    paid_by = request.form.get("paid_by", purchase.paid_by).strip().upper()
    notes = request.form.get("notes", "").strip()

    cat_ids = request.form.getlist("category_id[]")
    quantities = request.form.getlist("quantity[]")
    amounts = request.form.getlist("amount[]")

    valid_items = []
    total_amount = Decimal("0.00")

    for cid, qty, amt in zip(cat_ids, quantities, amounts):
        amount_dec = parse_decimal(amt, "0.00")
        if cid and amount_dec > Decimal("0.00"):
            valid_items.append(
                PurchaseItem(
                    category_id=int(cid),
                    quantity=qty.strip(),
                    amount=amount_dec,
                )
            )
            total_amount += amount_dec

    if not valid_items:
        flash("Add at least one ingredient with an amount greater than 0.", "danger")
        return redirect(request.referrer or url_for("purchases"))

    purchase.purchase_date = purchase_date
    purchase.paid_by = paid_by
    purchase.notes = notes
    purchase.total_amount = total_amount
    purchase.items = valid_items

    db.session.commit()
    flash(f"Updated purchase ({format_inr(total_amount)} paid by {paid_by}).", "success")
    return redirect(request.referrer or url_for("purchases"))


@app.route("/purchases/category", methods=["POST"])
@login_required
def add_category():
    name = " ".join(request.form.get("name", "").split())
    if not name:
        flash("Category name cannot be empty.", "danger")
        return redirect(url_for("purchases"))

    exists = IngredientCategory.query.filter(func.lower(IngredientCategory.name) == name.lower()).first()
    if exists:
        flash(f"Category '{exists.name}' already exists.", "warning")
    else:
        db.session.add(IngredientCategory(name=name))
        db.session.commit()
        flash(f"Added category '{name}'.", "success")

    return redirect(url_for("purchases"))


@app.route("/purchases/<int:purchase_id>/delete", methods=["POST"])
@login_required
def delete_purchase(purchase_id):
    purchase = db.session.get(Purchase, purchase_id)
    if purchase:
        db.session.delete(purchase)
        db.session.commit()
        flash("Purchase deleted.", "info")
    return redirect(request.referrer or url_for("purchases"))


# --- Capital & Partner Reimbursements ---

@app.route("/capital", methods=["POST"])
@login_required
def add_capital():
    entry_date = parse_date(request.form.get("entry_date"))
    entry_type = request.form.get("entry_type", "REIMBURSEMENT")
    partner_name = request.form.get("partner_name", "ACCOUNT").strip().upper()
    amount = parse_decimal(request.form.get("amount"), "0.00")
    notes = request.form.get("notes", "").strip()

    if amount <= Decimal("0.00"):
        flash("Amount must be greater than 0.", "danger")
        return redirect(url_for("dashboard"))

    db.session.add(
        CapitalEntry(
            entry_date=entry_date,
            entry_type=entry_type,
            partner_name=partner_name,
            amount=amount,
            notes=notes,
        )
    )
    db.session.commit()
    flash(f"Recorded {entry_type.title()} of {format_inr(amount)} ({partner_name}).", "success")
    return redirect(url_for("dashboard"))


@app.route("/capital/<int:entry_id>/delete", methods=["POST"])
@login_required
def delete_capital(entry_id):
    entry = db.session.get(CapitalEntry, entry_id)
    if entry:
        db.session.delete(entry)
        db.session.commit()
        flash("Capital entry removed.", "info")
    return redirect(url_for("dashboard"))


# --- Excel Import & Export ---

@app.route("/import-excel", methods=["POST"])
@login_required
def import_excel():
    file = request.files.get("excel_file")
    if not file or not file.filename.lower().endswith(".xlsx"):
        flash("Please upload a valid .xlsx file.", "danger")
        return redirect(url_for("dashboard"))

    try:
        from excel_io import import_workbook_into_db
        summary = import_workbook_into_db(file)
        flash(
            f"Import complete: {summary['sales']} sales and {summary['purchases']} purchases added.",
            "success",
        )
    except Exception as exc:
        db.session.rollback()
        flash(f"Excel import failed: {exc}", "danger")

    return redirect(url_for("dashboard"))


@app.route("/export-excel")
@login_required
def export_excel():
    selected_month = request.args.get("month", "").strip()
    try:
        from excel_io import build_export_workbook
        output = build_export_workbook(month_str=selected_month or None)
        suffix = selected_month if selected_month else f"ALL_{date.today().strftime('%Y%m%d')}"
        filename = f"FAKHRI_BITES_{suffix}.xlsx"
        return send_file(
            output,
            as_attachment=True,
            download_name=filename,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except Exception as exc:
        flash(f"Export failed: {exc}", "danger")
        return redirect(url_for("dashboard", month=selected_month))


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(debug=True)