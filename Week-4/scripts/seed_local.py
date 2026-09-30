#!/usr/bin/env python3
"""
Seed script for local Docker Compose development.
Inserts the same data as Week 3 - 1000 products, 500 users, 5000 orders.

Usage (with docker compose running):
  export DATABASE_URL="postgresql://appuser:localpassword@localhost:5432/microservicesdb"
  python3 scripts/seed_local.py

Or run inside the order container:
  docker compose exec order python3 -c "exec(open('seed.py').read())"
"""
import os
import random
import uuid
from datetime import datetime, timedelta

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg2://appuser:localpassword@localhost:5433/microservicesdb"
)

engine  = create_engine(DATABASE_URL, pool_size=5)
Session = sessionmaker(bind=engine)

CATEGORIES = ["electronics", "books", "clothing", "home",
               "sports", "toys", "food", "tools"]

# Create tables (OrderService creates them on startup, but run this
# before the container is up if needed)
CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS products (
    id VARCHAR(36) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    price FLOAT NOT NULL,
    stock_count INTEGER NOT NULL DEFAULT 100,
    category VARCHAR(100),
    weight_kg FLOAT DEFAULT 1.0,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    id VARCHAR(36) PRIMARY KEY,
    email VARCHAR(255) UNIQUE NOT NULL,
    name VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS orders (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL,
    status VARCHAR(50) DEFAULT 'pending',
    total_amount FLOAT NOT NULL,
    shipping_cost FLOAT NOT NULL,
    payment_provider VARCHAR(50),
    shipping_method VARCHAR(50),
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS order_items (
    id VARCHAR(36) PRIMARY KEY,
    order_id VARCHAR(36) NOT NULL,
    product_id VARCHAR(36) NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price FLOAT NOT NULL
);
"""


def seed():
    with engine.begin() as conn:
        conn.execute(text(CREATE_TABLES))
        print("Cleaning previous database records...")
        conn.execute(text("TRUNCATE TABLE order_items, orders, products, users CASCADE;"))
    print("Database cleaned. Ready to seed.")

    db = Session()

    print("Seeding 1000 products...")
    products = []
    for i in range(1000):
        pid = str(uuid.uuid4())
        db.execute(text("""
            INSERT INTO products (id, name, description, price, stock_count, category, weight_kg)
            VALUES (:id, :name, :desc, :price, :stock, :cat, :weight)
            ON CONFLICT (id) DO NOTHING
        """), {
            "id": pid,
            "name": f"Product {i+1:04d}",
            "desc": f"A fine {CATEGORIES[i % len(CATEGORIES)]} product",
            "price": round(random.uniform(5.99, 299.99), 2),
            "stock": random.randint(10, 500),
            "cat": CATEGORIES[i % len(CATEGORIES)],
            "weight": round(random.uniform(0.1, 10.0), 2),
        })
        products.append(pid)
        if (i + 1) % 200 == 0:
            db.commit()
            print(f"  {i+1}/1000 products")

    db.commit()
    print("  ✓ 1000 products")

    print("Seeding 500 users...")
    users = []
    for i in range(500):
        uid = str(uuid.uuid4())
        db.execute(text("""
            INSERT INTO users (id, email, name)
            VALUES (:id, :email, :name)
            ON CONFLICT (email) DO NOTHING
        """), {
            "id": uid,
            "email": f"user{i+1:04d}@lab.example.com",
            "name": f"Lab User {i+1}",
        })
        users.append(uid)
    db.commit()
    print("  ✓ 500 users")

    print("Seeding 5000 orders...")
    for i in range(5000):
        oid = str(uuid.uuid4())
        uid = random.choice(users)
        pid = random.choice(products)
        qty = random.randint(1, 3)
        price = round(random.uniform(5.99, 299.99), 2)
        db.execute(text("""
            INSERT INTO orders (id, user_id, status, total_amount, shipping_cost,
                                payment_provider, shipping_method)
            VALUES (:id, :uid, :status, :total, :ship, :provider, :method)
        """), {
            "id": oid, "uid": uid,
            "status": random.choice(["confirmed", "shipped", "delivered"]),
            "total": round(price * qty + 5.99, 2),
            "ship": 5.99, "provider": "stub", "method": "flat_rate",
        })
        db.execute(text("""
            INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
            VALUES (:id, :oid, :pid, :qty, :price)
        """), {"id": str(uuid.uuid4()), "oid": oid, "pid": pid,
               "qty": qty, "price": price})

        if (i + 1) % 500 == 0:
            db.commit()
            print(f"  {i+1}/5000 orders")

    db.commit()
    db.close()
    print("\nSeed complete. Ready for local testing.")


if __name__ == "__main__":
    seed()
