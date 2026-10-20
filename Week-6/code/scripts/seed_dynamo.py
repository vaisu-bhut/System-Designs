import os, json, random, uuid, boto3
from decimal import Decimal

TABLE = os.environ['INVENTORY_TABLE']
db = boto3.resource('dynamodb').Table(TABLE)
CATS = ['electronics','books','clothing','home','sports','toys','food','tools']

with db.batch_writer() as batch:
    for i in range(1000):
        batch.put_item(Item={
            'product_id': str(uuid.uuid4()),
            'name': 'Product {:04d}'.format(i+1),
            'description': 'A {} product'.format(CATS[i%8]),
            'price': Decimal(str(round(random.uniform(5.99,299.99),2))),
            'stock_count': Decimal('500'),
            'category': CATS[i%8],
            'weight_kg': Decimal(str(round(random.uniform(0.1,10.0),2))),
            'updated_at': str(__import__('time').time()),
        })
        if (i+1)%200==0:
            print('{}/1000 products'.format(i+1))

print('DynamoDB seed complete')