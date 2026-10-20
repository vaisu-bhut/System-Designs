import os, json, uuid
from sqlalchemy import create_engine, text

s = json.loads(os.environ['AURORA_SECRET'])
e = create_engine('postgresql+psycopg2://{}:{}@{}:{}/{}'.format(
    s['username'],s['password'],s['host'],s['port'],s['dbname']))

with e.begin() as c:
    for i in range(500):
        c.execute(text(
            'INSERT INTO users (id,email,name) VALUES (:id,:e,:n) ON CONFLICT (email) DO NOTHING'
        ),{'id':str(uuid.uuid4()),
           'e':'user{:04d}@lab.example.com'.format(i+1),
           'n':'Lab User {}'.format(i+1)})
print('Aurora users seeded')