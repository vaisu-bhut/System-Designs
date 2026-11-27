"""test_stack: what the synthesized CloudFormation template says. It proves the template is what we meant, not what AWS will do.   python3 tests/test_stack.py"""
import itertools, json, os, sys, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import aws_cdk as cdk
from aws_cdk import aws_apigateway as apigw
from aws_cdk.assertions import Template
from mail_gate import MailGate
from stack import MailGateDemoStack

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

def template(protect, throttle):
    return Template.from_stack(MailGateDemoStack(cdk.App(), "T", protect=protect, throttle=throttle)).to_json()

def of_type(t, kind):
    return [v for v in t["Resources"].values() if v["Type"] == kind]

def methods(t):
    """{(http method, resource path part): properties} for the three API methods, keyed by what they serve."""
    out = {}
    for m in of_type(t, "AWS::ApiGateway::Method"):
        p = m["Properties"]
        kind = "health" if p["Integration"]["Type"] == "MOCK" else ("send" if p["HttpMethod"] == "POST" else "search")
        out[kind] = p
    return out

def stage_settings(t):
    return {(s["ResourcePath"], s["HttpMethod"]): s for s in of_type(t, "AWS::ApiGateway::Stage")[0]["Properties"]["MethodSettings"]}

print("THE OPEN SERVER (no switches)")
t = template(False, False); m = methods(t)
check("three methods: send, search, health", sorted(m) == ["health", "search", "send"])
check("all three are open: authorization NONE, no scopes", all(p["AuthorizationType"] == "NONE" and "AuthorizationScopes" not in p for p in m.values()))
check("no authorizer exists", not of_type(t, "AWS::ApiGateway::Authorizer"))
check("the stage default throttle is 1,000 a second, burst 2,000, as in Week 8", stage_settings(t)[("/*", "*")]["ThrottlingRateLimit"] == 1000 and stage_settings(t)[("/*", "*")]["ThrottlingBurstLimit"] == 2000)
check("and there is no other throttle", list(stage_settings(t)) == [("/*", "*")])
check("the identity provider exists anyway (tokens can be fetched before the gate is switched on)", len(of_type(t, "AWS::Cognito::UserPool")) == 1 and len(of_type(t, "AWS::Cognito::UserPoolClient")) == 2)

print("\nTHE IDENTITY PROVIDER")
rs = of_type(t, "AWS::Cognito::UserPoolResourceServer")
check("one resource server, identifier 'mail', with exactly the scopes read and write", len(rs) == 1 and rs[0]["Properties"]["Identifier"] == "mail" and sorted(s["ScopeName"] for s in rs[0]["Properties"]["Scopes"]) == ["read", "write"])
clients = {c["Properties"]["ClientName"]: c["Properties"] for c in of_type(t, "AWS::Cognito::UserPoolClient")}
last = lambda c: json.dumps(c["AllowedOAuthScopes"])
check("two app clients: week10-writer and week10-reader", sorted(clients) == ["week10-reader", "week10-writer"])
check("both are machine clients: client_credentials is their ONLY flow (no user login, no code, no implicit)", all(c["AllowedOAuthFlows"] == ["client_credentials"] for c in clients.values()))
check("the writer may ask for mail/write only; the reader for mail/read only", len(clients["week10-writer"]["AllowedOAuthScopes"]) == 1 and '"/write"' in last(clients["week10-writer"]) and "/read" not in last(clients["week10-writer"]) and len(clients["week10-reader"]["AllowedOAuthScopes"]) == 1 and '"/read"' in last(clients["week10-reader"]) and "/write" not in last(clients["week10-reader"]))
check("both have a secret (a machine proves itself with it)", all(c["GenerateSecret"] is True for c in clients.values()))
check("only an administrator can create users (there are none, and there is no self sign-up)", of_type(t, "AWS::Cognito::UserPool")[0]["Properties"]["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"] is True)
dom = json.dumps(of_type(t, "AWS::Cognito::UserPoolDomain")[0]["Properties"]["Domain"])
check("the domain prefix ends with the account id, so it is unique in the Region, and has no reserved words", "AWS::AccountId" in dom and not any(w in dom.split("AWS::AccountId")[0].lower() for w in ("aws", "amazon", "cognito")))

print("\nTHE GATE SWITCHED ON (protect)")
t = template(True, False); m = methods(t)
check("POST /emails needs the Cognito authorizer and the scope mail/write", m["send"]["AuthorizationType"] == "COGNITO_USER_POOLS" and m["send"]["AuthorizationScopes"] == ["mail/write"])
check("GET /search needs the Cognito authorizer and the scope mail/read", m["search"]["AuthorizationType"] == "COGNITO_USER_POOLS" and m["search"]["AuthorizationScopes"] == ["mail/read"])
check("GET /health stays open on purpose", m["health"]["AuthorizationType"] == "NONE")
az = of_type(t, "AWS::ApiGateway::Authorizer")
check("exactly one authorizer, of type COGNITO_USER_POOLS, reading the Authorization header", len(az) == 1 and az[0]["Properties"]["Type"] == "COGNITO_USER_POOLS" and az[0]["Properties"]["IdentitySource"] == "method.request.header.Authorization")
check("protect alone adds no throttle", list(stage_settings(t)) == [("/*", "*")])

print("\nTHE THROTTLE SWITCHED ON (throttle)")
t = template(False, True); s = stage_settings(t)
check("GET /search gets its own throttle: 2 a second, burst 4", ("/~1search", "GET") in s and s[("/~1search", "GET")]["ThrottlingRateLimit"] == 2 and s[("/~1search", "GET")]["ThrottlingBurstLimit"] == 4)
check("the stage default is unchanged, and nothing else is throttled", s[("/*", "*")]["ThrottlingRateLimit"] == 1000 and len(s) == 2)
check("the switches are independent: throttle alone leaves every method open", all(p["AuthorizationType"] == "NONE" for p in methods(t).values()))
both = template(True, True)
check("both switches together do both", methods(both)["send"]["AuthorizationType"] == "COGNITO_USER_POOLS" and ("/~1search", "GET") in stage_settings(both))

print("\nHYGIENE")
for protect, throttle in itertools.product([False, True], repeat=2):
    t = template(protect, throttle)
    out = t["Outputs"]
    assert all(k in out for k in ("ApiEndpoint", "TokenEndpoint", "UserPoolId", "WriterClientId", "ReaderClientId", "TableName"))
    assert "secret" not in json.dumps([o["Value"] for o in out.values()]).lower()      # the VALUES: a description may say the word
check("every combination has the outputs the scripts need, and no output carries a secret", True)
t = template(True, True)
check("tables, the user pool and the log group are deleted with the stack (nothing is left to pay for)", all(v.get("DeletionPolicy") == "Delete" for k in ("AWS::DynamoDB::Table", "AWS::Cognito::UserPool", "AWS::Logs::LogGroup") for v in of_type(t, k)))
check("the stack does not touch the account-wide API Gateway logging role", not of_type(t, "AWS::ApiGateway::Account"))
fn = of_type(t, "AWS::Lambda::Function")
check("one Lambda, Python 3.12, told the table name", len(fn) == 1 and fn[0]["Properties"]["Runtime"] == "python3.12" and "TABLE_NAME" in fn[0]["Properties"]["Environment"]["Variables"])
actions = {a for pol in of_type(t, "AWS::IAM::Policy") for st in pol["Properties"]["PolicyDocument"]["Statement"] for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])}
check("the Lambda may read and write the table and do nothing else in DynamoDB", all(a.startswith("dynamodb:") for a in actions) and "dynamodb:Query" in actions and "dynamodb:PutItem" in actions and "dynamodb:DeleteTable" not in actions and "dynamodb:*" not in actions)

print("\nTHE OPENSEARCH SWITCH (search)")
ENV = cdk.Environment(account="123456789012", region="us-east-1")
def search_template(search, **kw):
    return Template.from_stack(MailGateDemoStack(cdk.App(), "T", protect=True, throttle=True, search=search, env=ENV, **kw)).to_json()
def lambda_props(t):
    return of_type(t, "AWS::Lambda::Function")[0]["Properties"]
def es_statements(t):
    return [st for pol in of_type(t, "AWS::IAM::Policy") for st in pol["Properties"]["PolicyDocument"]["Statement"] if any(a.startswith("es:") for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]]))]
off, on = search_template(False), search_template(True)
check("search OFF: the Lambda knows only its table, has no permission on any search domain, and has a 10 second timeout", list(lambda_props(off)["Environment"]["Variables"]) == ["TABLE_NAME"] and not es_statements(off) and lambda_props(off)["Timeout"] == 10 and lambda_props(off)["MemorySize"] == 512)
v = lambda_props(on)["Environment"]["Variables"]
check("search ON: the Lambda is told the domain's address and a NEW index name (the Week 9 index is left alone)", v["SEARCH_ENDPOINT"].startswith("https://search-week9-search-") and v["SEARCH_ENDPOINT"].endswith(".us-east-1.es.amazonaws.com") and v["SEARCH_INDEX"] == "gate-emails")
st = es_statements(on)
check("it may do four things, on ONE domain and nothing else: es:ESHttpGet, Head, Post, Put on domain/week9-search/*", len(st) == 1 and sorted(st[0]["Action"]) == ["es:ESHttpGet", "es:ESHttpHead", "es:ESHttpPost", "es:ESHttpPut"] and st[0]["Resource"] == "arn:aws:es:us-east-1:123456789012:domain/week9-search/*", st[0]["Resource"] if st else "none")
check("search ON gives the Lambda room for a signed round trip: 20 seconds", lambda_props(on)["Timeout"] == 20)
check("both ways the Lambda has 512 MB: CPU grows with memory, and a cold start with boto3 at 128 MB took seconds", lambda_props(on)["MemorySize"] == 512 and lambda_props(off)["MemorySize"] == 512)
check("this stack NEVER creates or deletes a search domain: destroying it cannot destroy the Week 9 domain", not of_type(on, "AWS::OpenSearchService::Domain") and not of_type(on, "AWS::Elasticsearch::Domain") and not of_type(off, "AWS::OpenSearchService::Domain"))
other = search_template(True, search_domain="my-domain", search_endpoint="https://search-my-domain-abc.us-east-1.es.amazonaws.com")
check("another domain can be named: the permission and the address follow it", es_statements(other)[0]["Resource"].endswith("domain/my-domain/*") and lambda_props(other)["Environment"]["Variables"]["SEARCH_ENDPOINT"].endswith("search-my-domain-abc.us-east-1.es.amazonaws.com"))
check("an output says what answers GET /search", "dynamodb" == off["Outputs"]["SearchBackend"]["Value"] and "opensearch https://search-week9-search-" in on["Outputs"]["SearchBackend"]["Value"])
check("search does not disturb the gate: the same authorizers, scopes and throttle", methods(on)["search"]["AuthorizationScopes"] == ["mail/read"] and ("/~1search", "GET") in stage_settings(on))

print("\nTHE GATE IS REUSABLE")
class Other(cdk.Stack):
    def __init__(self, scope, cid):
        super().__init__(scope, cid)
        gate = MailGate(self, "Gate", protect=True, throttle=False)
        api = apigw.RestApi(self, "Api", deploy_options=apigw.StageOptions(method_options=gate.throttle_options()))
        for path in ("a", "b"):
            api.root.add_resource(path).add_method("GET", apigw.MockIntegration(), **gate.method_options("read"))
t = Template.from_stack(Other(cdk.App(), "O")).to_json()
check("the same construct protects an unrelated API (the way it will protect the Week 8 server)", all(p["AuthorizationType"] == "COGNITO_USER_POOLS" and p["AuthorizationScopes"] == ["mail/read"] for p in (m["Properties"] for m in of_type(t, "AWS::ApiGateway::Method"))) and len(of_type(t, "AWS::ApiGateway::Authorizer")) == 1)

print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
