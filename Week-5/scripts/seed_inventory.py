#!/usr/bin/env python3
"""
Seed the DynamoDB inventory table with 50 products.
Run after cdk deploy before any load testing.

Usage:
  export AWS_DEFAULT_REGION=us-east-1
  python3 scripts/seed_inventory.py
"""
import boto3
import os
import uuid
import random

INVENTORY_TABLE = os.getenv("INVENTORY_TABLE", "week5-inventory")

dynamodb = boto3.resource("dynamodb")
table    = dynamodb.Table(INVENTORY_TABLE)

PRODUCTS = [
    ("Laptop Pro 15",     "electronics", 1299.99, 50),
    ("Wireless Mouse",    "electronics",   29.99, 200),
    ("USB-C Hub",         "electronics",   49.99, 150),
    ("Mechanical Keyboard","electronics", 129.99, 75),
    ("Monitor 27in",      "electronics",  349.99, 30),
    ("Python Cookbook",   "books",         39.99, 100),
    ("System Design Book","books",         44.99, 80),
    ("Clean Code",        "books",         34.99, 120),
    ("Running Shoes",     "sports",        89.99, 60),
    ("Yoga Mat",          "sports",        25.99, 90),
] + [
    (f"Product {i:03d}", random.choice(["home","tools","clothing"]),
     round(random.uniform(9.99, 199.99), 2),
     random.randint(5, 300))
    for i in range(40)
]

def seed():
    print(f"Seeding {len(PRODUCTS)} products into {INVENTORY_TABLE}...")
    with table.batch_writer() as batch:
        for name, category, price, stock in PRODUCTS:
            product_id = str(uuid.uuid4())
            batch.put_item(Item={
                "product_id":   product_id,
                "name":         name,
                "category":     category,
                "price":        str(price),
                "stock_count":  stock,
                "updated_at":   "2026-01-01T00:00:00Z",
            })
            print(f"  ok {name} (stock: {stock})")

    print(f"\nDone. {len(PRODUCTS)} products seeded.")
    print("\nSample product IDs (use in load test orders):")
    response = table.scan(Limit=5)
    for item in response["Items"]:
        print(f"  {item['product_id']}  {item['name']}")

if __name__ == "__main__":
    seed()
