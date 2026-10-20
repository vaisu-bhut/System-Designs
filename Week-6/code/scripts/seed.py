"""
Seed script for Week 6 - Data Storage lab.

Populates:
  - DynamoDB: 1000 products with stock counts
  - Aurora: 500 users (orders created by load test)

Run from inside the OrderService or InventoryService container:
  python3 /tmp/seed.py

Or via GitHub Gist and curl inside the container.

The script reads credentials from environment variables
already injected by ECS task definition.
"""
import json
import os
import random
import uuid
from decimal import Decimal

import boto3
from sqlalchemy import create_engine, text

INVENTORY_TABLE = os.environ["INVENTORY_TABLE"]
AURORA_SECRET   = json.loads(os.environ.get("AURORA_SECRET", "{}"))

AURORA_URL = "postgresql://{}:{}@{}:{}/{}".format(
    AURORA_SECRET.get("username", "appuser"),
    AURORA_SECRET.get("password", ""),
    AURORA_SECRET.get("host", "localhost"),
    AURORA_SECRET.get("port", 5432),
    AURORA_SECRET.get("dbname", "orderdb"),
)

dynamodb = boto3.resource("dynamodb")
table    = dynamodb.Table(INVENTORY_TABLE)
engine   = create_engine(AURORA_URL)

CATEGORIES = ["electronics", "books", "clothing", "home",
               "sports", "toys", "food", "tools"]


def seed_dynamo():
    print("Seeding 1000 products into DynamoDB {}...".format(INVENTORY_TABLE))
    with table.batch_writer() as batch:
        for i in range(1000):
            pid = str(uuid.uuid4())
            batch.put_item(Item={
                "product_id":  pid,
                "name":        "Product {:04d}".format(i + 1),
                "description": "A {} product".format(CATEGORIES[i % 8]),
                "price":       Decimal(str(round(random.uniform(5.99, 299.99), 2))),
                "stock_count": Decimal(str(random.randint(50, 500))),
                "category":    CATEGORIES[i % 8],
                "weight_kg":   Decimal(str(round(random.uniform(0.1, 10.0), 2))),
                "updated_at":  str(int(__import__("time").time())),
            })
            if (i + 1) % 200 == 0:
                print("  {}/1000 products".format(i + 1))
    print("DynamoDB seed complete")


def seed_aurora():
    print("Seeding 500 users into Aurora...")
    with engine.begin() as conn:
        for i in range(500):
            uid = str(uuid.uuid4())
            conn.execute(text("""
                INSERT INTO users (id, email, name)
                VALUES (:id, :email, :name)
                ON CONFLICT (email) DO NOTHING
            """), {
                "id":    uid,
                "email": "user{:04d}@lab.example.com".format(i + 1),
                "name":  "Lab User {}".format(i + 1),
            })
    print("Aurora seed complete")


def print_sample():
    print("\nSample DynamoDB product IDs for payload.csv:")
    response = table.scan(Limit=5)
    for item in response.get("Items", []):
        print("  {}  {}".format(item["product_id"], item["name"]))

    print("\nSample Aurora user IDs for payload.csv:")
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT id, email FROM users LIMIT 5")).fetchall()
        for row in rows:
            print("  {}  {}".format(row[0], row[1]))


if __name__ == "__main__":
    seed_dynamo()
    seed_aurora()
    print_sample()
    print("\nSeed complete. Ready for load testing.")
