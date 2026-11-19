"""
test_lib: exact tests of the two library modules. No cluster, no network.   python3 tests/test_lib.py
The BM25 arithmetic is recomputed a second, differently written way and compared; the recommender is checked across Python hash seeds.
"""
import math
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from lib.mini_search import MiniIndex, TINY, analyze                                                           # noqa: E402
from lib.recs import Recommender, hit_rate, hit_rate_known, holdout, known_item_pairs, make_world           # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def bm25_naive(corpus, query, doc_id, k1=1.2, b=0.75, legacy=False):
    """A second implementation, written differently on purpose: plain loops, no Counter, no postings."""
    tokens = {d: re.findall(r"[a-z0-9]+", t.lower()) for d, t in corpus.items()}
    N = len(tokens)
    avgdl = sum(len(t) for t in tokens.values()) / N
    total = 0.0
    for term in sorted(set(re.findall(r"[a-z0-9]+", query.lower()))):
        n = sum(1 for t in tokens.values() if term in t)
        tf = tokens[doc_id].count(term)
        if n == 0 or tf == 0:
            continue
        idf = math.log(1 + (N - n + 0.5) / (n + 0.5))
        part = tf / (tf + k1 * (1 - b + b * len(tokens[doc_id]) / avgdl))
        total += idf * part * ((k1 + 1) if legacy else 1)
    return total


print("THE TEACHING SEARCH ENGINE")
mini = MiniIndex()
for k, v in TINY.items():
    mini.add(k, v)
check("analyzer: lowercase, split on anything that is not a letter or digit", analyze("Invoice 1042: payment DUE, Friday!") == ["invoice", "1042", "payment", "due", "friday"] and analyze("newsletter-special_edition") == ["newsletter", "special", "edition"])
queries = ["invoice payment", "budget meeting", "invoice", "friday", "newsletter travel", "nothing matches this"]
worst = max(abs(dict(mini.search(q, 10)).get(d, 0.0) - bm25_naive(TINY, q, d)) for q in queries for d in TINY)
check("BM25 equals a second, independently written implementation for every document and query", worst < 1e-12, f"largest difference {worst:.1e}")
legacy = MiniIndex(legacy=True)
for k, v in TINY.items():
    legacy.add(k, v)
ratios = [legacy.search("invoice payment", 8)[i][1] / mini.search("invoice payment", 8)[i][1] for i in range(5)]
check("the OpenSearch 2.x form scores exactly 2.2 times the 3.x form with the default k1, and ranks the same", all(abs(r - 2.2) < 1e-12 for r in ratios) and [d for d, _ in legacy.search("invoice payment", 8)] == [d for d, _ in mini.search("invoice payment", 8)])
check("the lecture's ranking of 'invoice payment': d1, d7, d3, d8, d5", [d for d, _ in mini.search("invoice payment", 5)] == ["d1", "d7", "d3", "d8", "d5"])
check("rarity beats repetition: d7 (payment once) outranks d3 (invoice three times)", dict(mini.search("invoice payment", 8))["d7"] > dict(mini.search("invoice payment", 8))["d3"])
credit = [tf / (tf + 1.2) for tf in range(1, 51)]                 # tf_part for a document of average length, 1 to 50 mentions
gains = [b - a for a, b in zip(credit, credit[1:])]
check("saturation: every extra mention adds LESS than the one before, and the credit never reaches 1", all(g > 0 for g in gains) and all(g2 < g1 for g1, g2 in zip(gains, gains[1:])) and max(credit) < 1,
      f"credit at 1, 5, 10, 50 mentions: {credit[0]:.2f}, {credit[4]:.2f}, {credit[9]:.2f}, {credit[49]:.2f}")
flip = {}
for b in (0.0, 0.75):
    m = MiniIndex(b=b)
    for k, v in TINY.items():
        m.add(k, v)
    flip[b] = [d for d, _ in m.search("budget meeting", 8)]
check("the length knob b flips the order of the two budget emails (b=0: d5 first; b=0.75: d2 first)", flip[0.0] == ["d5", "d2"] and flip[0.75] == ["d2", "d5"], str(flip))
before = mini.N
mini.add("d8", "Invoice payment received")
fresh = MiniIndex()
for k, v in {**TINY, "d8": "Invoice payment received"}.items():
    fresh.add(k, v)
check("an update (same id) replaces the document: N unchanged and scores identical to a freshly built index", mini.N == before and mini.search("invoice payment", 8) == fresh.search("invoice payment", 8))
mini.remove("d8")
check("remove() takes a document out of the postings and the statistics", "d8" not in mini.length and all("d8" not in p for p in mini.postings.values()) and mini.N == before - 1)
check("a query with no matching term returns nothing", mini.search("zzz", 3) == [])

print("\nTHE RECOMMENDER")
items, topic_of, users = make_world()
rec = Recommender(users, items, topic_of)
pairs = holdout(users)
subs = sum(len(v) for v in users.values())
check("the world: 400 users, 2,155 subscriptions, 270 users with five or more", len(users) == 400 and subs == 2155 and len(pairs) == 270)
_, _, users2 = make_world(seed=7)
_, _, users3 = make_world(seed=8)
check("the world is reproducible for a seed and different for another seed", users == users2 and users != users3)
hits_pop = round(hit_rate(rec.popularity, pairs) * len(pairs)); hits_cf = round(hit_rate(rec.cf, pairs) * len(pairs))
check("hit rate at 5: popularity 93 of 270 (34.4%), collaborative filtering 198 of 270 (73.3%)", (hits_pop, hits_cf) == (93, 198), f"{hits_pop}, {hits_cf}")
script = "import sys; sys.path.insert(0, %r); from lib.recs import *; i, t, u = make_world(); r = Recommender(u, i, t); p = holdout(u); print(hit_rate(r.popularity, p), hit_rate(r.cf, p), r.popular[:12])" % ROOT
outs = {s: subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env={**os.environ, "PYTHONHASHSEED": s}).stdout for s in ("1", "2", "3")}
check("the numbers and the popularity order are identical under three different hash seeds", len(set(outs.values())) == 1 and outs["1"].strip() != "")
check("a user with no history: collaborative filtering returns nothing, popularity returns five", rec.cf(set()) == [] and len(rec.popularity(set())) == 5)
rows = {n: (hit_rate_known(rec.cf, known_item_pairs(users, n)), hit_rate_known(rec.popularity, known_item_pairs(users, n))) for n in (1, 2, 3, 5)}
check("with ONE known item collaborative filtering already beats popularity, on the same users and hidden items (50.1% against 29.1%)",
      rows[1][0] > rows[1][1] and abs(rows[1][0] - 0.501) < 0.001 and abs(rows[1][1] - 0.291) < 0.001, f"{rows[1][0]:.1%} against {rows[1][1]:.1%}")
check("accuracy rises with the number of known items (50.1%, 55.7%, 62.4%, 72.1%)", [round(rows[n][0], 3) for n in (1, 2, 3, 5)] == [0.501, 0.557, 0.624, 0.721], str([f"{rows[n][0]:.1%}" for n in (1, 2, 3, 5)]))
table9, table3, table1 = rec.build_table(9), rec.build_table(3), rec.build_table(1)
rate = lambda t: hit_rate(lambda h: Recommender.from_table(h, t), pairs)
check("a table of 9 neighbours per item (360 entries) matches the full computation (73.3%); 3 neighbours give 58.1%; 1 gives 34.8%",
      abs(rate(table9) - hit_rate(rec.cf, pairs)) < 1e-12 and round(rate(table3), 3) == 0.581 and round(rate(table1), 3) == 0.348 and sum(len(v) for v in table9.values()) == 360)
before_recs = Recommender.from_table(users["u000"], table3)
saved_co, saved_subs = dict(rec.co), rec.subscribers.copy()
rec.co.clear(); rec.subscribers.clear()
after_recs = Recommender.from_table(users["u000"], table3)
rec.co.update(saved_co); rec.subscribers.update(saved_subs)
check("the pre-generated table answers on its own: wipe the co-occurrence data and the same recommendations come back", before_recs == after_recs and len(after_recs) == 5)
rec.add_item("tech-digest-new", "tech")
check("a new item nobody has subscribed to is in nobody's collaborative-filtering list", not any("tech-digest-new" in rec.cf(p, 10) for p in users.values()))
check("the blend gives a tech reader the new item in the last slot and four collaborative ones", rec.blend({"tech-digest-0", "tech-digest-3"})[-1] == "tech-digest-new" and len(rec.blend({"tech-digest-0", "tech-digest-3"})) == 5)
check("the blend for an empty history is empty (the popularity fallback is still needed)", rec.blend(set()) == [])
tie_script = "import sys; sys.path.insert(0, %r); from lib.recs import *; i, t, u = make_world(); r = Recommender(u, i, t); r.add_item('tech-digest-new', 'tech'); print(r.blend({'tech-digest-0', 'finance-digest-0'}))" % ROOT
tie = {s: subprocess.run([sys.executable, "-c", tie_script], capture_output=True, text=True, env={**os.environ, "PYTHONHASHSEED": s}).stdout for s in ("1", "2", "3", "4", "5")}
check("a history split evenly between two topics gives the SAME blend under five different hash seeds", len(set(tie.values())) == 1 and tie["1"].strip() != "")
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
