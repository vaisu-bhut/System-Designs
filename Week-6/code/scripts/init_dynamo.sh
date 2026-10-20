#!/bin/sh
set -e
if aws dynamodb describe-table --table-name week6-inventory --endpoint-url http://dynamodb-local:8000 > /dev/null 2>&1; then
  echo "Table already exists, skipping"
else
  echo "Creating week6-inventory table..."
  aws dynamodb create-table \
    --table-name week6-inventory \
    --attribute-definitions \
      AttributeName=product_id,AttributeType=S \
      AttributeName=category,AttributeType=S \
    --key-schema AttributeName=product_id,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST \
    --global-secondary-indexes '[{"IndexName":"category-index","KeySchema":[{"AttributeName":"category","KeyType":"HASH"},{"AttributeName":"product_id","KeyType":"RANGE"}],"Projection":{"ProjectionType":"ALL"}}]' \
    --endpoint-url http://dynamodb-local:8000
  echo "Table created successfully"
fi
