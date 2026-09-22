#!/usr/bin/env python3
"""
Seed script — run once after cdk deploy, before Artillery.

Inserts realistic-volume data so load test latency profiles
reflect production-like query costs:
  - 1,000 products across 8 categories
  - 500 users
  - 5,000 historical orders (tests index efficiency)

Usage:
  export DATABASE_URL=postgresql://appuser:password@rds-endpoint:5432/monolithdb
  python3 seed.py
"""
import os
import random
import uuid
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Import models (run from app/ directory)
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../app"))
from models.orm import Base, Product, User, Order, OrderItem

DATABASE_URL = os.environ["DATABASE_URL"]
engine       = create_engine(DATABASE_URL, pool_size=5)
Session      = sessionmaker(bind=engine)

CATEGORIES = ["electronics", "books", "clothing", "home", "sports", "toys", "food", "tools"]


def seed():
    Base.metadata.create_all(bind=engine)
    db = Session()

    print("Seeding products...", flush=True)
    products = []
    for i in range(1000):
        p = Product(
            id=str(uuid.uuid4()),
            name=f"Product {i+1:04d}",
            description=f"A fine {CATEGORIES[i % len(CATEGORIES)]} product",
            price=round(random.uniform(5.99, 299.99), 2),
            stock_count=random.randint(10, 500),
            category=CATEGORIES[i % len(CATEGORIES)],
            weight_kg=round(random.uniform(0.1, 10.0), 2),
        )
        products.append(p)
    db.bulk_save_objects(products)
    db.commit()
    print(f"  ✓ {len(products)} products", flush=True)

    print("Seeding users...", flush=True)
    users = []
    for i in range(500):
        u = User(
            id=str(uuid.uuid4()),
            email=f"user{i+1:04d}@lab.example.com",
            name=f"Lab User {i+1}",
        )
        users.append(u)
    db.bulk_save_objects(users)
    db.commit()
    print(f"  ✓ {len(users)} users", flush=True)

    print("Seeding historical orders...", flush=True)
    orders = []
    items  = []
    for i in range(5000):
        user    = random.choice(users)
        product = random.choice(products)
        qty     = random.randint(1, 3)
        total   = round(product.price * qty + 5.99, 2)
        created = datetime.utcnow() - timedelta(days=random.randint(0, 90))

        o = Order(
            id=str(uuid.uuid4()),
            user_id=user.id,
            status=random.choice(["confirmed", "shipped", "delivered"]),
            total_amount=total,
            shipping_cost=5.99,
            payment_provider="stub",
            shipping_method="flat_rate",
            created_at=created,
            updated_at=created,
        )
        orders.append(o)
        items.append(OrderItem(
            id=str(uuid.uuid4()),
            order_id=o.id,
            product_id=product.id,
            quantity=qty,
            unit_price=product.price,
        ))

        if i % 500 == 0:
            db.bulk_save_objects(orders)
            db.bulk_save_objects(items)
            db.commit()
            orders, items = [], []
            print(f"  {i+1}/5000", flush=True)

    if orders:
        db.bulk_save_objects(orders)
        db.bulk_save_objects(items)
        db.commit()

    print("  ✓ 5,000 historical orders", flush=True)
    db.close()
    print("\nSeed complete. Ready for load testing.", flush=True)


if __name__ == "__main__":
    seed()
