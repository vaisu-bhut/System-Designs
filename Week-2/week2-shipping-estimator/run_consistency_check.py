#!/usr/bin/env python3
"""
run_consistency_check.py

All-in-one consistency measurement tool based on Section 8.6 of sd-persistance.ipynb.
Automates:
1. Calling POST /estimate on your live API endpoint to generate a fresh quote_id.
2. Discovering or using your deployed DynamoDB quotes table.
3. Measuring Direct DynamoDB Consistency (50x ConsistentRead=False vs 50x ConsistentRead=True)
   reporting real latency and ConsumedCapacity (0.5 vs 1.0 RCU).
4. Measuring End-to-End API Gateway Consistency (GET /quotes/{id} vs GET /quotes/{id}?consistent=true).

Usage:
    python run_consistency_check.py <API_ENDPOINT_URL> [TABLE_NAME]

Example:
    python run_consistency_check.py https://abc123xyz.execute-api.us-east-1.amazonaws.com
"""

import sys
import os
import time
import statistics
import json
import requests
import boto3

DEFAULT_API_ENDPOINT = "https://tx8dqdm35j.execute-api.us-east-1.amazonaws.com"
DEFAULT_TABLE_NAME = "Week2ShippingEstimatorStack-QuotesTable820F70F6-6K6YTC8P3R94"

ITERATIONS = 50


def find_dynamodb_table_name(provided_table=None):
    """Find DynamoDB table name from argument, environment, or CloudFormation stack."""
    if provided_table:
        return provided_table
    if os.environ.get("QUOTES_TABLE"):
        return os.environ.get("QUOTES_TABLE")

    # Try discovering from CloudFormation stack outputs
    for stack_name in ("Week2ShippingEstimatorStack", "ShippingEstimatorStack"):
        try:
            cfn = boto3.client("cloudformation")
            stacks = cfn.describe_stacks(StackName=stack_name)
            for output in stacks["Stacks"][0].get("Outputs", []):
                if output.get("OutputKey") == "QuotesTableName":
                    return output.get("OutputValue")
        except Exception:
            pass

    # Try discovering by scanning table names
    try:
        ddb_client = boto3.client("dynamodb")
        tables = ddb_client.list_tables().get("TableNames", [])
        for tbl in tables:
            if ("ShippingEstimatorStack" in tbl or "Week2ShippingEstimatorStack" in tbl) and "QuotesTable" in tbl:
                return tbl
    except Exception:
        pass

    return DEFAULT_TABLE_NAME


def create_quote(api_endpoint):
    """Call POST /estimate to create a new quote and return quote_id and payload."""
    url = api_endpoint.rstrip("/") + "/estimate"
    payload = {
        "weight_kg": 5.0,
        "destination_zone": "regional",
        "speed_tier": "express"
    }
    
    print(f"\n[1/3] Creating test quote via {url}...")
    start = time.perf_counter()
    response = requests.post(url, json=payload, timeout=10)
    elapsed = (time.perf_counter() - start) * 1000
    
    if response.status_code not in (200, 201):
        print(f"[-] Failed to create quote. HTTP {response.status_code}: {response.text}")
        sys.exit(1)
        
    data = response.json()
    quote_id = data.get("quote_id")
    print(f"[+] Successfully created Quote ID: {quote_id} (in {elapsed:.2f}ms)")
    print(f"    Payload: {json.dumps(data)}")
    return quote_id


def benchmark_dynamodb_direct(table_name, quote_id):
    """Benchmark raw DynamoDB direct reads (Eventually vs Strongly Consistent)."""
    print(f"\n[2/3] Benchmarking raw DynamoDB direct reads on table '{table_name}' ({ITERATIONS} iterations each)...")
    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)
    
    # Confirm item exists
    check = table.get_item(Key={"quote_id": quote_id})
    if "Item" not in check:
        print(f"[-] Quote ID {quote_id} not found in DynamoDB table {table_name}.")
        return None
        
    # Eventually consistent (ConsistentRead=False)
    eventual_durations = []
    eventual_capacity = None
    for _ in range(ITERATIONS):
        t0 = time.perf_counter()
        resp = table.get_item(
            Key={"quote_id": quote_id},
            ConsistentRead=False,
            ReturnConsumedCapacity="TOTAL"
        )
        eventual_durations.append(time.perf_counter() - t0)
        eventual_capacity = resp.get("ConsumedCapacity", {}).get("CapacityUnits")
        
    # Strongly consistent (ConsistentRead=True)
    strong_durations = []
    strong_capacity = None
    for _ in range(ITERATIONS):
        t0 = time.perf_counter()
        resp = table.get_item(
            Key={"quote_id": quote_id},
            ConsistentRead=True,
            ReturnConsumedCapacity="TOTAL"
        )
        strong_durations.append(time.perf_counter() - t0)
        strong_capacity = resp.get("ConsumedCapacity", {}).get("CapacityUnits")
        
    return {
        "eventual_latencies_ms": [d * 1000 for d in eventual_durations],
        "strong_latencies_ms": [d * 1000 for d in strong_durations],
        "eventual_capacity": eventual_capacity,
        "strong_capacity": strong_capacity,
    }


def benchmark_api_gateway(api_endpoint, quote_id):
    """Benchmark API Gateway endpoint (GET /quotes/{id} vs GET /quotes/{id}?consistent=true)."""
    print(f"\n[3/3] Benchmarking API Gateway end-to-end reads ({ITERATIONS} iterations each)...")
    base_url = f"{api_endpoint.rstrip('/')}/quotes/{quote_id}"
    
    # Eventual reads
    api_eventual_durations = []
    for _ in range(ITERATIONS):
        t0 = time.perf_counter()
        requests.get(base_url, timeout=10)
        api_eventual_durations.append((time.perf_counter() - t0) * 1000)
        
    # Strong reads
    api_strong_durations = []
    for _ in range(ITERATIONS):
        t0 = time.perf_counter()
        requests.get(f"{base_url}?consistent=true", timeout=10)
        api_strong_durations.append((time.perf_counter() - t0) * 1000)
        
    return {
        "api_eventual_ms": api_eventual_durations,
        "api_strong_ms": api_strong_durations,
    }


def print_results(ddb_results, api_results):
    """Print the final comparison report formatted according to sd-persistance.ipynb."""
    print("\n" + "=" * 70)
    print("           CAP / PACELC READ CONSISTENCY BENCHMARK RESULTS")
    print("=" * 70)
    
    if ddb_results:
        ev_mean = statistics.mean(ddb_results["eventual_latencies_ms"])
        ev_median = statistics.median(ddb_results["eventual_latencies_ms"])
        st_mean = statistics.mean(ddb_results["strong_latencies_ms"])
        st_median = statistics.median(ddb_results["strong_latencies_ms"])
        
        print("\n--- 1. Raw DynamoDB Direct Latency (boto3) ---")
        print(f"  Eventually consistent (ConsistentRead=False):  mean = {ev_mean:6.3f} ms | median = {ev_median:6.3f} ms")
        print(f"  Strongly consistent   (ConsistentRead=True):   mean = {st_mean:6.3f} ms | median = {st_median:6.3f} ms")
        
        print("\n--- 2. Read Capacity Units (RCU) Consumed per Call ---")
        print(f"  Eventually consistent: {ddb_results['eventual_capacity']} RCU")
        print(f"  Strongly consistent:   {ddb_results['strong_capacity']} RCU")
        
        if ddb_results['strong_capacity'] and ddb_results['eventual_capacity']:
            ratio = ddb_results['strong_capacity'] / ddb_results['eventual_capacity']
            print(f"  Cost Ratio (Strong / Eventual): {ratio:.1f}x")
            
    if api_results:
        api_ev_mean = statistics.mean(api_results["api_eventual_ms"])
        api_ev_median = statistics.median(api_results["api_eventual_ms"])
        api_st_mean = statistics.mean(api_results["api_strong_ms"])
        api_st_median = statistics.median(api_results["api_strong_ms"])
        
        print("\n--- 3. End-to-End API Gateway + Lambda Latency ---")
        print(f"  GET /quotes/{{id}}                   :  mean = {api_ev_mean:6.2f} ms | median = {api_ev_median:6.2f} ms")
        print(f"  GET /quotes/{{id}}?consistent=true   :  mean = {api_st_mean:6.2f} ms | median = {api_st_median:6.2f} ms")

    print("\n" + "=" * 70)
    print("PACELC Theorem Validation:")
    print("  - Normal Operation (Else branch): choose Latency (L) vs Consistency (C).")
    print("  - Eventually Consistent reads return from any replica (0.5 RCU, lower cost & latency).")
    print("  - Strongly Consistent reads check the leader replica (1.0 RCU, exactly 2x capacity cost).")
    print("=" * 70 + "\n")


def main():
    if len(sys.argv) > 1:
        api_endpoint = sys.argv[1].strip()
    else:
        api_endpoint = DEFAULT_API_ENDPOINT
        print(f"[*] Using default API endpoint: {api_endpoint}")

    provided_table = sys.argv[2].strip() if len(sys.argv) > 2 else None
    
    table_name = find_dynamodb_table_name(provided_table)
    print(f"[*] Target DynamoDB Table: {table_name}")

    # 1. Create quote
    quote_id = create_quote(api_endpoint)
    
    # 2. Benchmark raw DynamoDB
    ddb_results = None
    if table_name:
        ddb_results = benchmark_dynamodb_direct(table_name, quote_id)
        
    # 3. Benchmark API Gateway
    api_results = benchmark_api_gateway(api_endpoint, quote_id)
    
    # 4. Report
    print_results(ddb_results, api_results)


if __name__ == "__main__":
    main()
