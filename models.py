from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


def utc_now():
    return datetime.now(timezone.utc)


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="user", nullable=False)  # admin, user
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    password_requests = db.relationship(
        "PasswordRequest",
        backref="user",
        cascade="all, delete-orphan",
        lazy=True,
    )

    @property
    def is_admin(self):
        return self.role == "admin"

    def set_password(self, raw_password):
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        return check_password_hash(self.password_hash, raw_password)


class PasswordRequest(db.Model):
    __tablename__ = "password_requests"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    new_password_hash = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(20), default="PENDING", nullable=False)  # PENDING, APPROVED, REJECTED
    note = db.Column(db.String(255), default="")
    requested_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    reviewed_at = db.Column(db.DateTime, nullable=True)


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    rate_under_1kg = db.Column(db.Numeric(10, 2), nullable=False)
    rate_1kg_plus = db.Column(db.Numeric(10, 2), nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    sales = db.relationship("Sale", backref="product", lazy=True)


class Sale(db.Model):
    __tablename__ = "sales"

    id = db.Column(db.Integer, primary_key=True)
    sale_date = db.Column(db.Date, default=date.today, nullable=False, index=True)
    customer_name = db.Column(db.String(120), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False)
    quantity_kg = db.Column(db.Numeric(10, 3), nullable=False)
    rate_per_kg = db.Column(db.Numeric(10, 2), nullable=False)
    discount = db.Column(db.Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    total_amount = db.Column(db.Numeric(10, 2), nullable=False)
    delivery_status = db.Column(db.String(20), default="PENDING", nullable=False)  # PENDING, DONE, CANCELLED
    payment_mode = db.Column(db.String(20), default="ONLINE", nullable=False)      # ONLINE, CASH, NONE
    is_paid = db.Column(db.Boolean, default=False, nullable=False)
    notes = db.Column(db.String(255), default="")
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)


class IngredientCategory(db.Model):
    __tablename__ = "ingredient_categories"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)

    items = db.relationship("PurchaseItem", backref="category", lazy=True)


class Purchase(db.Model):
    __tablename__ = "purchases"

    id = db.Column(db.Integer, primary_key=True)
    purchase_date = db.Column(db.Date, default=date.today, nullable=False, index=True)
    paid_by = db.Column(db.String(50), nullable=False, index=True)  # ACCOUNT, ZAHABIYA, HATIM
    total_amount = db.Column(db.Numeric(10, 2), nullable=False)
    notes = db.Column(db.String(255), default="")
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    items = db.relationship(
        "PurchaseItem",
        backref="purchase",
        cascade="all, delete-orphan",
        lazy=True,
    )


class PurchaseItem(db.Model):
    __tablename__ = "purchase_items"

    id = db.Column(db.Integer, primary_key=True)
    purchase_id = db.Column(db.Integer, db.ForeignKey("purchases.id"), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("ingredient_categories.id"), nullable=False)
    quantity = db.Column(db.String(50), default="")
    amount = db.Column(db.Numeric(10, 2), nullable=False)


class CapitalEntry(db.Model):
    __tablename__ = "capital_entries"

    id = db.Column(db.Integer, primary_key=True)
    entry_date = db.Column(db.Date, default=date.today, nullable=False, index=True)
    entry_type = db.Column(db.String(30), nullable=False)  # INITIAL_CAPITAL, INJECTION, REIMBURSEMENT, DRAWING
    partner_name = db.Column(db.String(50), default="ACCOUNT", nullable=False)  # ACCOUNT, ZAHABIYA, HATIM
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    notes = db.Column(db.String(255), default="")
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)


def compute_sale_total(product, qty_kg, custom_rate=None, discount=Decimal("0.00")):
    """Calculate tiered per-kg rate and final sale total with exact Decimal precision."""
    qty = Decimal(str(qty_kg))
    disc = Decimal(str(discount or "0.00"))

    if custom_rate is not None and str(custom_rate).strip() != "":
        rate = Decimal(str(custom_rate))
    else:
        rate = (
            Decimal(str(product.rate_1kg_plus))
            if qty >= Decimal("1.000")
            else Decimal(str(product.rate_under_1kg))
        )

    raw_total = (rate * qty) - disc
    final_total = max(raw_total, Decimal("0.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), final_total