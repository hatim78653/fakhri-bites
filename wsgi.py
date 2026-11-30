from datetime import date
from decimal import Decimal
from sqlalchemy.exc import IntegrityError
from app import app
from models import CapitalEntry, IngredientCategory, Product, User, db


def init_production_db():
    with app.app_context():
        db.create_all()
        try:
            # 1. Seed default users if database is empty
            if not User.query.first():
                default_users = [
                    ("admin", "0078653110", "admin"),
                    ("hatim", "hatim78653", "user"),
                    ("zahabiya", "zahabiya786110", "user"),
                ]
                for username, password, role in default_users:
                    u = User(username=username, role=role, is_active=True)
                    u.set_password(password)
                    db.session.add(u)

            # 2. Seed products if empty
            if not Product.query.first():
                db.session.add_all(
                    [
                        Product(
                            name="Golpapdi",
                            rate_under_1kg=Decimal("1200.00"),
                            rate_1kg_plus=Decimal("1100.00"),
                            is_active=True,
                        ),
                        Product(
                            name="Anda Na Mesub",
                            rate_under_1kg=Decimal("1300.00"),
                            rate_1kg_plus=Decimal("1200.00"),
                            is_active=True,
                        ),
                    ]
                )

            # 3. Seed ingredient categories if empty
            if not IngredientCategory.query.first():
                categories = [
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
                for name in categories:
                    db.session.add(IngredientCategory(name=name))

            # 4. Seed initial capital if empty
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
        except IntegrityError:
            db.session.rollback()


init_production_db()

if __name__ == "__main__":
    app.run()