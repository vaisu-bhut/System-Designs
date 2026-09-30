#!/usr/bin/env python3
"""
Generates payload.csv for Artillery load test.
Pulls real user_id and product_id values from the seeded DB.

Usage:
  export DATABASE_URL=postgresql://appuser:pass@host:5432/monolithdb
  python3 scripts/gen_payload.py > load-test/payload.csv
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../app"))

from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"])
print("user_id,product_id")
with engine.connect() as conn:
    users    = [r[0] for r in conn.execute(text("SELECT id FROM users ORDER BY random() LIMIT 200"))]
    products = [r[0] for r in conn.execute(text("SELECT id FROM products WHERE stock_count > 5 ORDER BY random() LIMIT 200"))]

import random
for _ in range(500):
    print(f"{random.choice(users)},{random.choice(products)}")
