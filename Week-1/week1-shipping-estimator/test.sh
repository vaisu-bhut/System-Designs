#!/bin/bash
ENDPOINT="https://2d4qjqppl4.execute-api.us-east-1.amazonaws.com/estimate"

run() {
  echo "=================================================="
  echo ">> $1"
  echo "--------------------------------------------------"
  echo "Payload: $2"
  echo "--------------------------------------------------"
  curl -s -w "\nHTTP Status: %{http_code}\n" -X POST "$ENDPOINT" \
    -H "Content-Type: application/json" \
    -d "$2"
  echo ""
  echo ""
}

echo "###### HAPPY PATH TESTS (Fig 8-10) ######"
echo ""

run "Fig 8: Standard Shipping (Local Zone)" \
  '{"weight_kg": 5, "destination_zone": "local", "speed_tier": "standard"}'

run "Fig 9: Express Shipping (Regional Zone)" \
  '{"weight_kg": 4, "destination_zone": "regional", "speed_tier": "express"}'

run "Fig 10: Overnight Shipping (International Zone)" \
  '{"weight_kg": 2, "destination_zone": "international", "speed_tier": "overnight"}'

echo "###### BREAK SCENARIOS (Fig 11-15) ######"
echo ""

run "Fig 11: Unsupported Speed Tier" \
  '{"weight_kg": 3, "destination_zone": "regional", "speed_tier": "teleport"}'

run "Fig 12: Invalid Destination Zone" \
  '{"weight_kg": 5, "destination_zone": "mars", "speed_tier": "standard"}'

run "Fig 13: Negative Package Weight" \
  '{"weight_kg": -10, "destination_zone": "local", "speed_tier": "standard"}'

run "Fig 14: Non-Numeric Weight" \
  '{"weight_kg": "heavy", "destination_zone": "local", "speed_tier": "standard"}'

echo "=================================================="
echo ">> Fig 15: Malformed JSON Payload"
echo "--------------------------------------------------"
echo 'Payload: {"weight_kg": 5, "destination_zone":'
echo "--------------------------------------------------"
curl -s -w "\nHTTP Status: %{http_code}\n" -X POST "$ENDPOINT" \
  -H "Content-Type: application/json" \
  -d '{"weight_kg": 5, "destination_zone":'
echo ""

echo "###### DONE ######"