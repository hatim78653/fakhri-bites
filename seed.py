import os
from datetime import date
from decimal import Decimal
from dotenv import load_dotenv
from flask import Flask
from models import CapitalEntry, IngredientCategory, Product, User, db

load_dotenv()


def seed_database():
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URI", "sqlite:///fakhri_bites.db")
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    db.init_app(app)

    with app.app_context():
        db.create_all()

        # 1. Seed Users (Admin + Partners)
        default_users = [
            ("admin", "0078653110", "admin"),
            ("hatim", "hatim78653", "user"),
            ("zahabiya", "zahabiya786110", "user"),
        ]
        for username, password, role in default_users:
            if not User.query.filter_by(username=username).first():
                u = User(username=username, role=role, is_active=True)
                u.set_password(password)
                db.session.add(u)

        # 2. Products & Tiered Rates
        default_products = [
            ("Golpapdi", Decimal("1200.00"), Decimal("1100.00")),
            ("Anda Na Mesub", Decimal("1300.00"), Decimal("1200.00")),
        ]
        for name, under_1kg, one_kg_plus in default_products:
            if not Product.query.filter_by(name=name).first():
                db.session.add(
                    Product(
                        name=name,
                        rate_under_1kg=under_1kg,
                        rate_1kg_plus=one_kg_plus,
                        is_active=True,
                    )
                )

        # 3. Ingredient & Supply Categories
        default_categories = [
            "Ghee",
            "Sooji",
            "Gol (Jaggery)",
            "Badam",
            "Pista",
            "Kaju",
            "Buru",
            "Anda",
            "Mawo",
            "Packing Box",
            "Aato",
        ]
        for cat_name in default_categories:
            if not IngredientCategory.query.filter_by(name=cat_name).first():
                db.session.add(IngredientCategory(name=cat_name))

        # 4. Initial Capital (Rs. 1,500)
        if not CapitalEntry.query.filter_by(entry_type="INITIAL_CAPITAL").first():
            db.session.add(
                CapitalEntry(
                    entry_date=date.today(),
                    entry_type="INITIAL_CAPITAL",
                    partner_name="ACCOUNT",
                    amount=Decimal("1500.00"),
                    notes="Initial business capital",
                )
            )

        db.session.commit()
        print("Database ready and seeded!")
        print(
            f"Users: {User.query.count()} | "
            f"Products: {Product.query.count()} | "
            f"Categories: {IngredientCategory.query.count()}"
        )


if __name__ == "__main__":
    seed_database()