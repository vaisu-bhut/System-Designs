# week9-search-recs

Companion code for the Week 9 lecture on search and recommendations. It continues the Week 8 email server: the documents you search are the
Week 8 emails, and the recommender suggests newsletters. Python standard library only: there is nothing to `pip install`.

## What is in it

    lib/mini_search.py        a search engine in about 40 lines: an inverted index plus BM25 (the same code as the lecture notebook)
    lib/recs.py               popularity, item-to-item collaborative filtering, the pre-generated similar-items table, and the new-item blend
    scripts/os_client.py      a tiny OpenSearch client (HTTP and JSON, nothing else) with a BulkResult that makes the "errors flag" lesson explicit
    scripts/load_emails.py    puts the Week 8 emails into OpenSearch (explicit strict mapping, message_id as the document id)
    scripts/break_scenarios.py   A mapping explosion, B a search that never stops, C the cold start
    scripts/probe_timeouts.py    does a search timeout really stop the work? the same heavy query on indexes of several sizes
    tests/test_lib.py         exact tests of the two library modules
    tests/test_scripts.py     runs every script end to end against a STAND-IN server (read the warning below)
    tests/fake_opensearch.py  the stand-in server
    tests/it_opensearch.py    the integration script: run it against a REAL OpenSearch

## Quick start

You need Docker and Python 3.

**1. Start OpenSearch.** This is the single-node, security-off command from the OpenSearch quickstart, which says it is for test environments
only. I made it detached and named, and gave it a modest memory limit:

    docker pull opensearchproject/opensearch:latest
    docker run -d --name opensearch -p 9200:9200 -p 9600:9600 -e "discovery.type=single-node" -e "DISABLE_SECURITY_PLUGIN=true" -e "OPENSEARCH_JAVA_OPTS=-Xms1g -Xmx1g" opensearchproject/opensearch:latest

**2. Wait a little, then check it answers** (it takes some seconds to start):

    curl http://localhost:9200

You should see JSON that includes the version. Note the version number: pin that exact image in the lecture notes.

**3. Run the integration script first.** It checks the claims the lecture marks "to confirm" and prints PASS, FAIL or OBSERVED for each:

    python3 tests/it_opensearch.py

**4. Load the emails** (the Week 8 practice day, or the 500,000-email day):

    python3 scripts/load_emails.py path/to/emails.csv

**5. Run the break scenarios:**

    python3 scripts/break_scenarios.py a
    python3 scripts/break_scenarios.py b
    python3 scripts/break_scenarios.py c --cluster

**6. The timeout probe** (a few minutes: it builds indexes of 3,000, 20,000 and 100,000 documents and runs a heavy query three ways on each):

    python3 scripts/probe_timeouts.py

**7. When you are done:**

    docker stop opensearch
    docker rm opensearch

If you start the container WITH the security plugin (no `DISABLE_SECURITY_PLUGIN`), the cluster answers on https and needs a password: set
`OPENSEARCH_URL=https://localhost:9200`, `OPENSEARCH_USER`, `OPENSEARCH_PASSWORD` and `OPENSEARCH_INSECURE=1` (the demo certificate is self-signed).

## The three Break scenarios

**A. Mapping explosion.** Documents whose attribute NAMES come from users make the default dynamic mapping create a field for every new name.
The documented default limit is 1000 fields. The script indexes 1,200 such documents, shows how many survive, and shows that every bulk call
answers HTTP 200 anyway: a client that does not read the `errors` flag loses documents silently. Two fixes follow: `flat_object` (one field for
the unbounded part) and `dynamic: strict` (refuse the undeclared, loudly).

**B. A search that never stops.** A deliberately heavy `script_score` query, calibrated to take several seconds on your machine. It runs with no
timeout (the default is none: confirmed on 3.9.0), then with a request `timeout`, then with `cancel_after_time_interval`. OBSERVED on a real 3.9.0
with 3,000 documents: a 300 ms timeout did NOT shorten a 2.7 s query (it ran to the end and then reported `timed_out: true`), and a 300 ms cancel
also ran to the end and then failed with HTTP 500. The script prints whether each limit shortened the request. `--contend N` runs N heavy queries
at once. `scripts/probe_timeouts.py` repeats the experiment on larger indexes to see whether the answer depends on size.

**C. The cold start.** On the local recommender: a user with no history gets an empty list from collaborative filtering, one known item is already
enough to beat popularity, and a brand-new item can never be recommended by collaborative filtering until it gets a deliberate exploration slot.
With `--cluster`, the same ideas on OpenSearch with `significant_terms` and `more_like_this`.
