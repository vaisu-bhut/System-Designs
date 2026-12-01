"""test_demo: the demo script, against the offline stand-in and against a fake `aws` command.   python3 tests/test_demo.py

What this proves: our script and our handler behave as designed against a MODEL of the gate. It proves nothing about API Gateway or Cognito."""
import io, json, os, stat, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts")); sys.path.insert(0, os.path.join(HERE, "..", "scripts", "standin"))
import gate_demo as D
import local_standin as S
from tokens import jwks, verify_strict

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

def demo(protect, throttle):
    server, cfg = S.make_server(protect, throttle)
    try:
        buf = io.StringIO()
        return D.run(cfg, quiet=2.3, out=lambda s="": buf.write(s + "\n")), buf.getvalue(), cfg
    finally:
        server.shutdown()

print("THE GATE FULLY ON (protect and throttle)")
res, text, cfg = demo(True, True)
check("every door answers exactly what the model says: 200, 401, 403, 201, 401, 403, 200, 401", all(r["status"] == r["model"] for r in res["rows"]), [r["status"] for r in res["rows"]])
c = res["flood"]["counts"]
check("the flood of 10 gets 4 through and 6 throttled (rate 2 a second, burst 4; one more is allowed if the flood is spread over half a second)", c.get(200) in (4, 5) and c.get(429) == 10 - c.get(200, 0), f"{c}, spread {res['flood']['spread']:.2f} s")
check("the flood is simultaneous enough to mean something: all 10 finished within a quarter of a second", res["flood"]["spread"] < 0.25, f"{res['flood']['spread']:.2f} s")
check("the 429 carries no Retry-After, as the model assumes", res["flood"]["retry_after"] is False and res["flood"]["body429"] == {"message": "Too Many Requests"})
check("the tokens carry exactly one scope each: the writer mail/write, the reader mail/read", res["tokens"]["writer"]["scope"] == "mail/write" and res["tokens"]["reader"]["scope"] == "mail/read")
sent = res["rows"][3]["body"]
check("the real handler recorded WHO sent the message: the writer's client id, from the verified token", sent["sent_by"] == cfg["writer"]["id"])
check("and the search answer says who asked, and found the message just sent", res["rows"][6]["body"]["caller"] == cfg["reader"]["id"] and res["rows"][6]["body"]["count"] == 1)
check("the output says the gate looks ON and prints the Appendix C items", "the gate looks ON" in text and "WHAT TO WRITE DOWN" in text and "Retry-After: no" in text)

print("\nTHE GATE OFF (a plain open deployment)")
res, text, cfg = demo(False, False)
check("an open server answers everything: no token 201, wrong scope 201, no token 200", [r["status"] for r in res["rows"]] == [200, 201, 201, 201, 200, 200, 200, 200])
check("the script flags every disagreement with the model", text.count("<-- differs") == 5)
check("nothing is throttled: all 10 of the flood succeed", res["flood"]["counts"] == {200: 10})
check("the server records that nobody asked who the sender was", res["rows"][1]["body"]["sent_by"] == "nobody-asked")
check("the output says the gate looks OFF and that no throttle was seen", "the gate looks OFF" in text and "throttle looks OFF" in text)

print("\nTHE GATE WITH OPENSEARCH BEHIND IT")
server, cfg = S.make_server(True, True, search=True)
try:
    buf = io.StringIO()
    res = D.run(cfg, quiet=2.3, out=lambda s="": buf.write(s + "\n"))
    check("the doors answer exactly as before with OpenSearch behind them", all(r["status"] == r["model"] for r in res["rows"]), [r["status"] for r in res["rows"]])
    answer = res["rows"][6]["body"]
    check("the search answer comes from OpenSearch, with a total, and finds the message just sent", answer["engine"] == "opensearch" and answer["total"] == 1 and answer["hits"][0]["subject"] == "Lantern festival")
    check("the message was indexed with the verified sender, through signed requests", all(r["signed"] for r in server.fake_search.requests) and list(server.fake_search.indices["gate-emails"]["docs"].values())[0]["sent_by"] == cfg["writer"]["id"])
    c = res["flood"]["counts"]
    check("the stricter throttle still holds the flood: 4 or 5 through, the rest throttled", c.get(200) in (4, 5) and c.get(429) == 10 - c.get(200, 0), c)
finally:
    server.shutdown(); server.fake_search_server.shutdown()

print("\nTHE SWITCHES ARE INDEPENDENT")
res, text, cfg = demo(False, True)
c = res["flood"]["counts"]
check("throttle alone: the doors are open but the flood is still held to 4 or 5 through, the rest throttled", [r["status"] for r in res["rows"]][1] == 201 and c.get(200) in (4, 5) and c.get(429) == 10 - c.get(200, 0), c)

print("\nTHE TOKEN ENDPOINT")
server, cfg = S.make_server(True, True)
try:
    token = D.fetch_token(cfg["token_endpoint"], cfg["writer"], "mail/write")["access_token"]
    claims = verify_strict(token, jwks(), S.ISSUER, cfg["writer"]["id"], int(__import__("time").time()), required_scope="mail/write")
    check("a token from the stand-in passes the notebook's STRICT validator (so the stand-in and the notebook speak the same JWT)", claims["scope"] == "mail/write")
    for label, client, scope in (("a wrong secret", {"id": cfg["writer"]["id"], "secret": "guess"}, "mail/write"), ("a scope the client was never given", cfg["writer"], "mail/read")):
        try:
            D.fetch_token(cfg["token_endpoint"], client, scope); ok = False
        except RuntimeError as e:
            ok = "refused" in str(e)
        check(f"the token endpoint refuses {label}, and the script says so", ok)
finally:
    server.shutdown()

print("\nREADING THE DEPLOYED STACK (with a fake `aws` command)")
shim_dir = tempfile.mkdtemp(); log = os.path.join(shim_dir, "calls.log")
shim = os.path.join(shim_dir, "aws")
open(shim, "w").write(f'''#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
open({log!r}, "a").write(" ".join(args) + "\\n")
if args[:2] == ["cloudformation", "describe-stacks"]:
    print(json.dumps([{{"OutputKey": k, "OutputValue": v}} for k, v in {{"ApiEndpoint": "https://x.execute-api.us-east-1.amazonaws.com/prod/", "TokenEndpoint": "https://week10-gate-1.auth.us-east-1.amazoncognito.com/oauth2/token", "UserPoolId": "us-east-1_ABC", "WriterClientId": "wid", "ReaderClientId": "rid", "TableName": "t"}}.items()]))
elif args[:2] == ["cognito-idp", "describe-user-pool-client"]:
    cid = args[args.index("--client-id") + 1]
    print(json.dumps({{"ClientId": cid, "ClientSecret": "secret-of-" + cid}}))
else:
    sys.exit(1)
''')
os.chmod(shim, os.stat(shim).st_mode | stat.S_IEXEC)
old_path = os.environ["PATH"]; os.environ["PATH"] = shim_dir + os.pathsep + old_path
try:
    cfg = D.load_config_aws("Week10GateStack", "us-east-1")
finally:
    os.environ["PATH"] = old_path
calls = open(log).read()
check("the stack outputs are read and the client secrets come from Cognito, not from the stack", cfg["api"].endswith("/prod/") and cfg["token_endpoint"].endswith("/oauth2/token") and cfg["writer"] == {"id": "wid", "secret": "secret-of-wid"} and cfg["reader"] == {"id": "rid", "secret": "secret-of-rid"})
check("it asked for the right stack, the right user pool and the right region", "--stack-name Week10GateStack" in calls and "--user-pool-id us-east-1_ABC" in calls and calls.count("--region us-east-1") == 3)

print("\nTHE COMMAND LINE")
server, cfg = S.make_server(True, True)
try:
    done = subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "gate_demo.py"), "--local", cfg["api"], "--quiet", "2.3"], capture_output=True, text=True, timeout=60)
    import re
    observed = re.search(r"observed: \{(.*?)\}", done.stdout)
    check("gate_demo.py --local runs end to end and exits 0, and its OBSERVED flood line shows throttling (not just the model's text)", done.returncode == 0 and "THE FLOOD" in done.stdout and observed is not None and "429" in observed.group(1), observed.group(0) if observed else "no observed line")
    done = subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "gate_demo.py"), "--local", cfg["api"], "--no-flood"], capture_output=True, text=True, timeout=60)
    check("--no-flood skips the flood", done.returncode == 0 and "THE FLOOD" not in done.stdout)
finally:
    server.shutdown()
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
