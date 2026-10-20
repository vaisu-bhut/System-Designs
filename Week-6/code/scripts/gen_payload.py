import os, json, random, boto3
from sqlalchemy import create_engine, text

TABLE = 'week6-inventory'
db = boto3.resource('dynamodb').Table(TABLE)
s = json.loads(os.environ['AURORA_SECRET'])
e = create_engine('postgresql+psycopg2://{}:{}@{}:{}/{}'.format(
    s['username'],s['password'],s['host'],s['port'],s['dbname']))

products = [r['product_id'] for r in db.scan(Limit=200)['Items']]
with e.connect() as c:
    users = [r[0] for r in c.execute(text('SELECT id FROM users LIMIT 200'))]

lines = ['user_id,product_id']
for _ in range(500):
    lines.append('{},{}'.format(random.choice(users), random.choice(products)))

with open('/tmp/payload.csv','w') as f:
    f.write('\n'.join(lines))
print('payload.csv written: {} lines'.format(len(lines)))