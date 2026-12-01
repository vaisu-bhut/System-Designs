"""
Tests the stack's OPTIONAL search index (cdk/stack.py): what it adds when it is switched on, and that switched off it changes NOTHING.

    ORIGINAL_STACK=/path/to/the/original/cdk/stack.py python3 tests/test_stack_search.py
ORIGINAL_STACK is the stack.py you started from (the one in email-key-wip.zip): with it, the test proves that with the switch off the template is
IDENTICAL to the original, resource for resource. Without it that one check is skipped (and says so).

This synthesizes templates; it deploys nothing and touches no AWS account.
"""
import importlib.util, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
CDK_DIR = os.path.join(HERE, "..", "cdk")
os.chdir(CDK_DIR)                                   # the stack names its Lambda folders relative to the cdk folder
sys.path.insert(0, CDK_DIR)
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

import aws_cdk as cdk
from aws_cdk.assertions import Template
import stack as current

ENDPOINT = "https://search-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com"
ENV = cdk.Environment(account="112764516604", region="us-east-1")
def synth(cls=None, **context):
    app = cdk.App(context=context)
    return Template.from_stack((cls or current.StreamProcessingStack)(app, "Week8StreamStack", env=ENV)).to_json()
def flat(x):
    """An IAM resource as readable text: the pieces CloudFormation joins at deploy time are shown as <Name>."""
    if isinstance(x, str): return x
    if "Fn::Join" in x: return x["Fn::Join"][0].join(flat(p) for p in x["Fn::Join"][1])
    if "Ref" in x: return "<" + x["Ref"] + ">"
    if "Fn::GetAtt" in x: return "<" + ".".join(x["Fn::GetAtt"]) + ">"
    return json.dumps(x)
def of_type(template, kind): return {i: r for i, r in template["Resources"].items() if r["Type"] == kind}
def only(template, kind, prefix=""):
    found = [r for i, r in of_type(template, kind).items() if i.startswith(prefix)]
    assert len(found) == 1, (kind, prefix, len(found)); return found[0]["Properties"]
def statements(template, policy_prefix):
    out = []
    for s in only(template, "AWS::IAM::Policy", policy_prefix)["PolicyDocument"]["Statement"]:
        actions = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
        resources = s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]
        out.append((sorted(actions), sorted(flat(r) for r in resources)))
    return out
def es_statements(template, policy_prefix): return [(a, r) for a, r in statements(template, policy_prefix) if any(x.startswith("es:") for x in a)]

print("THE ENDPOINT PARSER")
check("the real Week 9 endpoint gives the domain name week9-search (not search-week9-search) and its region",
      current.parse_search_endpoint(ENDPOINT) == ("week9-search", "us-east-1", ENDPOINT))
check("a trailing slash is dropped", current.parse_search_endpoint(ENDPOINT + "/")[2] == ENDPOINT)
bad = ["", None, "http://search-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com", "https://vpc-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com",
       "https://search-week9-search.us-east-1.es.amazonaws.com", "https://search-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.example.com",
       "https://search-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com/emails", "https://search-W9-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com"]
rejected = []
for b in bad:
    try: current.parse_search_endpoint(b)
    except ValueError: rejected.append(b)
check("it refuses plain http, a VPC endpoint, no hash, the wrong host, a path, a capital letter, and nothing", len(rejected) == len(bad), f"{len(rejected)} of {len(bad)}")

print("\nSWITCHED OFF")
off = synth()
original_path = os.environ.get("ORIGINAL_STACK")
if original_path:
    spec = importlib.util.spec_from_file_location("original_stack", original_path); original = importlib.util.module_from_spec(spec); spec.loader.exec_module(original)
    base = synth(original.StreamProcessingStack)
    check(f"with the switch off the template is IDENTICAL to the original stack's ({len(base['Resources'])} resources, every property, every output)", off == base)
else:
    base = None; print("  [SKIP] identical to the original: set ORIGINAL_STACK to the original stack.py to prove it")
check("no stream on the mail table, no Indexer, no index queue", "StreamSpecification" not in only(off, "AWS::DynamoDB::Table", "MailTable") and not any("Indexer" in i for i in off["Resources"])
      and not any("IndexFailures" in i for i in off["Resources"]))
check("the Reader has no OpenSearch setting, so /search answers from DynamoDB", not any(k.startswith("OPENSEARCH") for k in only(off, "AWS::Lambda::Function", "Reader")["Environment"]["Variables"]))
check("no search outputs", not ({"SearchEndpoint", "SearchIndex", "IndexFailuresQueueUrl"} & set(off["Outputs"])))

print("\nSWITCHED ON: what is added and what changes")
on = synth(search_endpoint=ENDPOINT)
reference = base or off
added = sorted(set(on["Resources"]) - set(reference["Resources"])); removed = set(reference["Resources"]) - set(on["Resources"])
kinds = {}
for i in added: kinds[on["Resources"][i]["Type"]] = kinds.get(on["Resources"][i]["Type"], 0) + 1
check("nothing is removed", not removed)
check("exactly these are added: 3 alarms, 1 queue, 1 function with its role and policy, 1 event source mapping, 1 log retention",
      kinds == {"AWS::CloudWatch::Alarm": 3, "AWS::SQS::Queue": 1, "AWS::Lambda::Function": 1, "AWS::IAM::Role": 1, "AWS::IAM::Policy": 1,
                "AWS::Lambda::EventSourceMapping": 1, "Custom::LogRetention": 1}, str(kinds))
changed = {}
for i, r in reference["Resources"].items():
    if r != on["Resources"][i]:
        before, after = r.get("Properties", {}), on["Resources"][i].get("Properties", {})
        changed[r["Type"] + ":" + i[:-8]] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))      # CDK ends every logical id with an 8-character hash
check("exactly four existing resources change, each in one property: the mail table (its stream), the Reader (its environment), the Reader's policy, the dashboard",
      changed == {"AWS::DynamoDB::Table:MailTable": ["StreamSpecification"], "AWS::Lambda::Function:Reader": ["Environment"],
                  "AWS::IAM::Policy:ReaderServiceRoleDefaultPolicy": ["PolicyDocument"], "AWS::CloudWatch::Dashboard:StreamDashboard": ["DashboardBody"]}, str(changed))
check("exactly three outputs are new: the endpoint, the index, the failure queue", set(on["Outputs"]) - set(reference["Outputs"]) == {"SearchEndpoint", "SearchIndex", "IndexFailuresQueueUrl"})
check("the Reader's other settings are untouched (tables, log level)",
      all(only(on, "AWS::Lambda::Function", "Reader")["Environment"]["Variables"][k] == only(off, "AWS::Lambda::Function", "Reader")["Environment"]["Variables"][k]
          for k in only(off, "AWS::Lambda::Function", "Reader")["Environment"]["Variables"]))

print("\nSWITCHED ON: the settings that matter")
check("the mail table writes NEW images to a stream", only(on, "AWS::DynamoDB::Table", "MailTable")["StreamSpecification"] == {"StreamViewType": "NEW_IMAGE"})
mapping = only(on, "AWS::Lambda::EventSourceMapping", "IndexerDynamoDB")
check("the stream feeds the Indexer from the start of the stream, 100 at a time, waiting at most 2 seconds",
      mapping["StartingPosition"] == "TRIM_HORIZON" and mapping["BatchSize"] == 100 and mapping["MaximumBatchingWindowInSeconds"] == 2, f"{mapping['StartingPosition']}, {mapping['BatchSize']}, {mapping['MaximumBatchingWindowInSeconds']}")
check("the Indexer reports WHICH records failed (only those are retried)", mapping.get("FunctionResponseTypes") == ["ReportBatchItemFailures"])
check("retries are BOUNDED (3 attempts, records no older than 6 hours): never the default of forever", mapping.get("MaximumRetryAttempts") == 3 and mapping.get("MaximumRecordAgeInSeconds") == 21600)
check("a failing batch is split to isolate the bad record, and the details of a discarded batch go to the failure queue",
      mapping.get("BisectBatchOnFunctionError") is True and "IndexFailuresQueue" in json.dumps(mapping.get("DestinationConfig", {}).get("OnFailure", {})))
indexer = only(on, "AWS::Lambda::Function", "Indexer")
check("the Indexer is Python 3.12, handler.lambda_handler, 60 s, 256 MB, with the domain's address, region and the index name",
      indexer["Runtime"] == "python3.12" and indexer["Handler"] == "handler.lambda_handler" and indexer["Timeout"] == 60 and indexer["MemorySize"] == 256
      and indexer["Environment"]["Variables"]["OPENSEARCH_URL"] == ENDPOINT and indexer["Environment"]["Variables"]["OPENSEARCH_REGION"] == "us-east-1"
      and indexer["Environment"]["Variables"]["OPENSEARCH_INDEX"] == "week8-mail")
reader_env = only(on, "AWS::Lambda::Function", "Reader")["Environment"]["Variables"]
check("the Reader gets the same three settings", reader_env["OPENSEARCH_URL"] == ENDPOINT and reader_env["OPENSEARCH_REGION"] == "us-east-1" and reader_env["OPENSEARCH_INDEX"] == "week8-mail")

print("\nSWITCHED ON: permissions (least privilege)")
reader_es = es_statements(on, "ReaderServiceRoleDefaultPolicy")
check("the Reader may do ONE thing in the domain: POST to week8-mail/_search",
      len(reader_es) == 1 and reader_es[0][0] == ["es:ESHttpPost"] and len(reader_es[0][1]) == 1 and reader_es[0][1][0].endswith(":es:us-east-1:112764516604:domain/week9-search/week8-mail/_search"), str(reader_es))
indexer_es = es_statements(on, "IndexerServiceRoleDefaultPolicy")
check("the Indexer may do TWO things: POST to _bulk, PUT the index; it cannot delete, read, or search",
      sorted((a[0], r[0].split("domain/")[1]) for a, r in indexer_es) == [("es:ESHttpPost", "week9-search/_bulk"), ("es:ESHttpPut", "week9-search/week8-mail")], str(indexer_es))
every = [(a, r) for pol in ("ReaderServiceRoleDefaultPolicy", "IndexerServiceRoleDefaultPolicy") for a, r in es_statements(on, pol)]
check("no OpenSearch permission uses a wildcard action, and every resource names the domain week9-search", all("*" not in x for a, _ in every for x in a) and all("domain/week9-search/" in x for _, rs in every for x in rs))
others = statements(on, "IndexerServiceRoleDefaultPolicy")
check("the event source gave the Indexer the right to read the stream and to write the failure queue",
      any("dynamodb:GetRecords" in a for a, _ in others) and any("sqs:SendMessage" in a for a, _ in others))
check("the Indexer has no permission on the mail table's data (it only reads the stream)", not any(any(x in ("dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query", "dynamodb:Scan") for x in a) for a, _ in others))

print("\nSWITCHED ON: alarms, dashboard, outputs")
alarms = {p["AlarmName"]: p for p in (r["Properties"] for r in of_type(on, "AWS::CloudWatch::Alarm").values())}
check("three new alarms: indexer iterator age (60 s), indexer errors, any batch the indexer gave up on",
      alarms["Week8-Indexer-IteratorAge"]["Threshold"] == 60000 and alarms["Week8-Indexer-Errors"]["Threshold"] == 5 and alarms["Week8-Index-Failures"]["Threshold"] == 0 and len(alarms) == len(of_type(on, "AWS::CloudWatch::Alarm")))
check("all three tell the alert topic", all(alarms[n]["AlarmActions"] for n in ("Week8-Indexer-IteratorAge", "Week8-Indexer-Errors", "Week8-Index-Failures")))
body = json.dumps(only(on, "AWS::CloudWatch::Dashboard", "StreamDashboard")["DashboardBody"])
check("the dashboard has the three new panels", all(t in body for t in ("Indexer iterator age", "Indexer invocations", "Index failures")))
check("the index queue keeps what it holds for 14 days", only(on, "AWS::SQS::Queue", "IndexFailuresQueue")["MessageRetentionPeriod"] == 14 * 24 * 3600 and only(on, "AWS::SQS::Queue", "IndexFailuresQueue")["QueueName"] == "week8-index-failures")

print("\nOTHER SETTINGS")
other = synth(search_endpoint=ENDPOINT, search_index="mail-test")
check("-c search_index=... renames the index everywhere: the settings and the permissions", only(other, "AWS::Lambda::Function", "Indexer")["Environment"]["Variables"]["OPENSEARCH_INDEX"] == "mail-test"
      and es_statements(other, "ReaderServiceRoleDefaultPolicy")[0][1][0].endswith("domain/week9-search/mail-test/_search"))
abroad = synth(search_endpoint="https://search-eu-mail-icigcvmmkvc7kjqxiwbxttdc2m.eu-west-1.es.amazonaws.com")
check("a domain in ANOTHER region: the permissions and the signing region name the domain's region (eu-west-1), not the stack's",
      es_statements(abroad, "ReaderServiceRoleDefaultPolicy")[0][1][0].endswith(":es:eu-west-1:112764516604:domain/eu-mail/week8-mail/_search")
      and only(abroad, "AWS::Lambda::Function", "Indexer")["Environment"]["Variables"]["OPENSEARCH_REGION"] == "eu-west-1")
try:
    synth(search_endpoint="http://nonsense"); refused = False
except ValueError:
    refused = True
check("a bad address stops the synthesis with a clear message, before anything could be deployed", refused)
check("an empty -c search_endpoint= is the same as no switch", synth(search_endpoint="") == off)

print("\nTHE REAL ENTRY POINT (app.py, run the way the CDK command runs it)")
import subprocess, tempfile
def cdk_synth(context):
    """What `cdk synth -c ...` does: run app.py with the context in CDK_CONTEXT_JSON and the output folder in CDK_OUTDIR, then read the template it wrote."""
    outdir = tempfile.mkdtemp()
    env = dict(os.environ, CDK_OUTDIR=outdir, CDK_CONTEXT_JSON=json.dumps(context))
    done = subprocess.run([sys.executable, "app.py"], cwd=CDK_DIR, capture_output=True, text=True, env=env, timeout=180)
    with open(os.path.join(outdir, "Week8StreamStack.template.json")) as f:
        return done.returncode, json.load(f)
code_on, via_app_on = cdk_synth({"search_endpoint": ENDPOINT})
check("app.py with -c search_endpoint=... writes a template for the stack Week8StreamStack with the Indexer, the stream and the three new outputs",
      code_on == 0 and any(i.startswith("Indexer") for i in via_app_on["Resources"]) and "StreamSpecification" in only(via_app_on, "AWS::DynamoDB::Table", "MailTable")
      and {"SearchEndpoint", "SearchIndex", "IndexFailuresQueueUrl"} <= set(via_app_on["Outputs"]))
code_off, via_app_off = cdk_synth({})
check("app.py with no context writes the plain stack: the same resources as the original, no Indexer, no stream", code_off == 0 and len(via_app_off["Resources"]) == 71 and not any("Indexer" in i for i in via_app_off["Resources"]))
bad_run = subprocess.run([sys.executable, "app.py"], cwd=CDK_DIR, capture_output=True, text=True, env=dict(os.environ, CDK_OUTDIR=tempfile.mkdtemp(), CDK_CONTEXT_JSON=json.dumps({"search_endpoint": "http://nonsense"})), timeout=180)
check("app.py with a bad address stops with a message about search_endpoint and no template: nothing could be deployed", bad_run.returncode != 0 and "search_endpoint must look like" in (bad_run.stderr + bad_run.stdout))

print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
