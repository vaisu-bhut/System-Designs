"""
test_cdk_stack: checks the template that cdk/stack.py generates.   python3 tests/test_cdk_stack.py

Needs the pinned library (pip install -r cdk/requirements.txt). No AWS account and no network: it only generates the template and reads it.

WHAT IT GUARDS: the settings that cost money or open a door if they drift. The construct's defaults are dangerous for this lab (removal policy RETAIN
leaves the domain billing after `cdk destroy`; the default node is far bigger than t3.small; TLS 1.0; HTTPS not enforced), so each is checked here.
The problems() function does the judging. The test then SABOTAGES a copy of the good template in six ways and checks that problems() notices each,
so a silent weakening of the checks themselves would fail the test too.
WHAT IT CANNOT SHOW: that AWS accepts the template and creates the domain. Only a real `cdk deploy` shows that.
"""
import copy
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CDK_DIR = os.path.join(ROOT, "cdk")
sys.path.insert(0, CDK_DIR)

try:
    import aws_cdk as cdk
    from aws_cdk import assertions
except ImportError:
    print("aws-cdk-lib is not installed: pip install -r cdk/requirements.txt")
    sys.exit(2)
from stack import DOMAIN_NAME, SearchDomainStack   # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def synth(account):
    env = cdk.Environment(account=account, region="us-east-1") if account else cdk.Environment(region="us-east-1")
    stack = SearchDomainStack(cdk.App(), "Week9SearchStack", env=env)
    return assertions.Template.from_stack(stack).to_json()


def problems(template):
    """Everything wrong with the template, as a list of sentences. An empty list means every guarded setting is as designed."""
    found = []
    resources = template.get("Resources", {})
    types = sorted(r["Type"] for r in resources.values())
    if types != ["AWS::OpenSearchService::Domain"]:
        return [f"the stack must be ONE domain and nothing else (no helper Lambda, role or custom resource); it contains {types}"]
    domain = next(iter(resources.values()))
    props = domain.get("Properties", {})
    if domain.get("DeletionPolicy") != "Delete" or domain.get("UpdateReplacePolicy") != "Delete":
        found.append("the removal policy is not DELETE: cdk destroy would LEAVE THE DOMAIN RUNNING AND BILLING")
    cluster = props.get("ClusterConfig", {})
    if cluster.get("InstanceType") != "t3.small.search":
        found.append(f"the node is {cluster.get('InstanceType')}, not t3.small.search (a much more expensive default)")
    if cluster.get("InstanceCount") != 1 or cluster.get("DedicatedMasterEnabled") or cluster.get("ZoneAwarenessEnabled"):
        found.append("the domain is not a single node without dedicated masters and zone awareness")
    if cluster.get("MultiAZWithStandbyEnabled") is not False:
        found.append("standby is not explicitly switched off (T3 cannot be used with standby)")
    ebs = props.get("EBSOptions", {})
    if (ebs.get("EBSEnabled"), ebs.get("VolumeSize"), ebs.get("VolumeType")) != (True, 10, "gp3"):
        found.append(f"the disk is not 10 GiB of gp3: {ebs}")
    if props.get("EngineVersion") != "OpenSearch_3.7":
        found.append(f"the engine version is {props.get('EngineVersion')}, not OpenSearch_3.7")
    endpoint = props.get("DomainEndpointOptions", {})
    if endpoint.get("EnforceHTTPS") is not True or endpoint.get("TLSSecurityPolicy") != "Policy-Min-TLS-1-2-2019-07":
        found.append(f"HTTPS is not enforced with TLS 1.2: {endpoint}")
    if props.get("NodeToNodeEncryptionOptions", {}).get("Enabled") is not True or props.get("EncryptionAtRestOptions", {}).get("Enabled") is not True:
        found.append("node-to-node encryption or encryption at rest is off")
    if "AdvancedSecurityOptions" in props or "VPCOptions" in props:
        found.append("fine-grained access control or a VPC appeared: this version is IAM-only on a public endpoint")
    if props.get("DomainName") != DOMAIN_NAME or not re.fullmatch(r"[a-z][a-z0-9-]{2,27}", str(props.get("DomainName"))):
        found.append(f"the domain name {props.get('DomainName')!r} is wrong or not a legal name")
    statements = props.get("AccessPolicies", {}).get("Statement", [])
    if len(statements) != 1:
        found.append(f"the access policy must have exactly one statement, it has {len(statements)}")
    else:
        st = statements[0]
        principal, resource = json.dumps(st.get("Principal")), json.dumps(st.get("Resource"))
        if st.get("Effect") != "Allow" or st.get("Action") != "es:ESHttp*":
            found.append(f"the statement must Allow exactly es:ESHttp*: {st.get('Effect')} {st.get('Action')}")
        if st.get("Principal") == "*" or '"*"' in principal or ":root" not in principal:
            found.append(f"the principal must be this account's root, never a wildcard: {principal}")
        if f"domain/{DOMAIN_NAME}/*" not in resource:
            found.append(f"the policy must cover only this domain's paths: {resource}")
    for name in ("DomainName", "DomainEndpoint", "DomainUrl"):
        if name not in template.get("Outputs", {}):
            found.append(f"the output {name} is missing")
    return found


print("THE REAL STACK")
with_account, without_account = synth("112764516604"), synth(None)
check("with an explicit account: every guarded setting is as designed", problems(with_account) == [], "; ".join(problems(with_account))[:150])
check("without an account (the account comes from CloudFormation at deploy time): the same, and the policy resolves through AWS::AccountId",
      problems(without_account) == [] and "AWS::AccountId" in json.dumps(without_account["Resources"]), "; ".join(problems(without_account))[:150])
domain = next(iter(with_account["Resources"].values()))
check("the stack is exactly one resource, tagged for the course", len(with_account["Resources"]) == 1 and {t["Key"] for t in domain["Properties"]["Tags"]} == {"course", "project"})

print("\nSABOTAGE: the judge must notice each change")
def sabotage(label, mutate, expect):
    broken = copy.deepcopy(with_account)
    mutate(next(iter(broken["Resources"].values())), broken)
    found = problems(broken)
    check(f"sabotage - {label}: noticed", any(expect in f for f in found), (found[0][:90] if found else "NOT NOTICED"))
sabotage("removal policy back to RETAIN", lambda d, t: d.update(DeletionPolicy="Retain", UpdateReplacePolicy="Retain"), "LEAVE THE DOMAIN RUNNING")
sabotage("the default r5.large.search node", lambda d, t: d["Properties"]["ClusterConfig"].update(InstanceType="r5.large.search"), "not t3.small.search")
sabotage("HTTPS not enforced and TLS 1.0", lambda d, t: d["Properties"]["DomainEndpointOptions"].update(EnforceHTTPS=False, TLSSecurityPolicy="Policy-Min-TLS-1-0-2019-07"), "HTTPS is not enforced")
sabotage("a wildcard principal (an open domain)", lambda d, t: d["Properties"]["AccessPolicies"]["Statement"][0].update(Principal={"AWS": "*"}), "never a wildcard")
sabotage("a Lambda helper resource appears", lambda d, t: t["Resources"].update(Helper={"Type": "AWS::Lambda::Function", "Properties": {}}), "ONE domain and nothing else")
sabotage("standby not switched off", lambda d, t: d["Properties"]["ClusterConfig"].pop("MultiAZWithStandbyEnabled"), "standby")

print("\nTHE FILES AROUND THE STACK")
pins = open(os.path.join(CDK_DIR, "requirements.txt")).read()
check("requirements.txt pins aws-cdk-lib==2.275.0, the version the Week 7 and 8 labs use", "aws-cdk-lib==2.275.0" in pins, f"installed here: {importlib.metadata.version('aws-cdk-lib')}")
cdk_json = json.load(open(os.path.join(CDK_DIR, "cdk.json")))
check("cdk.json runs app.py and defaults the region to us-east-1", cdk_json["app"] == "python3 app.py" and cdk_json["context"]["region"] == "us-east-1")
outdir = tempfile.mkdtemp()
run = subprocess.run([sys.executable, "app.py"], cwd=CDK_DIR, capture_output=True, text=True, env={**os.environ, "CDK_OUTDIR": outdir}, timeout=120)
written = os.listdir(outdir) if os.path.isdir(outdir) else []
check("app.py runs as the CDK CLI would run it and writes the stack's template", run.returncode == 0 and "Week9SearchStack.template.json" in written, (run.stderr.strip().split("\n")[-1][:80] if run.returncode else ""))
print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
sys.exit(0 if all(RESULTS) else 1)
