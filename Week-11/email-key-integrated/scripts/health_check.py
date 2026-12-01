#!/usr/bin/env python3
"""
health_check: one READ-ONLY look at the deployed mail server, and at its search index when the stack has one.

    python3 scripts/health_check.py                 the stack Week8StreamStack in us-east-1 (--stack, --region to change)
    python3 scripts/health_check.py --probe         also send ONE test email and time when it is readable and searchable (this one WRITES: one message)

It asks CloudFormation what was deployed and where, then looks at each part and prints PASS, WARN or FAIL:
  the stack's state; the API's /health and /stats; every Lambda (active and updated) and every event source (enabled, last result);
  the queues (the dead-letter queue and the failure queues must be empty); the alarms; the mail table;
  and, when the stack has a SearchEndpoint output: the domain, the table's stream, the Indexer's settings, the index (it exists, how far behind the
  table it is), a real search through the Reader on each engine, and the index-failure queue.
PASS = fine.  WARN = look, but it may be temporary (a deploy running, a queue draining, an index not filled yet).  FAIL = something is wrong.
Exit code 0 when there is no FAIL.  Without --probe it changes nothing: it only describes, gets and lists.

Needs: boto3 and AWS credentials that may describe the stack, the Lambdas, the queues, the table, the domain and the alarms; to read the index it signs
a request with the same credentials, which must be allowed to read the domain (your own administrator identity is).
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lambdas", "indexer"))
sys.path.insert(0, HERE)
try:
    from search_client import SearchClient, SearchError                  # noqa: E402
except ImportError:
    sys.exit("health_check.py shares code with the Indexer Lambda, so it must run inside the FULL email-key folder, with scripts/ next to lambdas/indexer/. "
             "Unzip email-key-with-search.zip and run it from there, as: python3 scripts/health_check.py")

STATUSES = []
ENDPOINT = re.compile(r"^https://search-(?P<name>[a-z][a-z0-9-]{2,27})-[a-z0-9]{26}\.(?P<region>[a-z0-9-]+)\.es\.amazonaws\.com/?$")


def say(status, text, detail=""):
    STATUSES.append(status)
    print(f"[ {status} ] {text}" + (f"\n         {detail}" if detail else ""), flush=True)


def http_get(url, timeout=30):
    """(status, parsed JSON) of a GET, or (None, message) when the address cannot be reached."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, str(exc)


def queue_depth(sqs, url):
    attributes = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
    return int(attributes["ApproximateNumberOfMessages"]), int(attributes["ApproximateNumberOfMessagesNotVisible"])


def check_stack(cf, name):
    try:
        stack = cf.describe_stacks(StackName=name)["Stacks"][0]
    except Exception as exc:                                                 # a stack that does not exist is an error from the service
        say("FAIL", f"the stack {name} cannot be described", f"{type(exc).__name__}: {str(exc)[:160]}")
        return None
    status = stack["StackStatus"]
    if status in ("CREATE_COMPLETE", "UPDATE_COMPLETE"):
        say("PASS", f"the stack {name} is {status}")
    elif status.endswith("_IN_PROGRESS"):
        say("WARN", f"the stack {name} is {status}: a deploy is still running; run this again when it ends")
    else:
        say("FAIL", f"the stack {name} is {status}", "a failed or rolled-back deploy: read the stack's events in CloudFormation")
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def check_api(base):
    status, body = http_get(base + "health")
    if status == 200 and body.get("status") == "ok":
        say("PASS", "the API answers GET /health with 200 and status ok")
    else:
        say("FAIL", "the API does not answer GET /health properly", f"{status}: {body}")
    status, stats = http_get(base + "stats")
    if status != 200:
        say("FAIL", "GET /stats does not answer 200", f"{status}: {stats}")
        return None
    totals = stats["totals"]
    delivered = totals["inbox"] + totals["late"]
    say("INFO", f"the mail table holds {delivered:,} delivered messages in {len(stats['mailboxes'])} mailboxes ({totals['inbox']:,} inbox, {totals['late']:,} late), "
                f"{totals['duplicates_collapsed']:,} duplicates collapsed, {totals['quarantined']:,} quarantined")
    return delivered


def check_function(lam, name):
    try:
        config = lam.get_function_configuration(FunctionName=name)
    except Exception as exc:
        say("FAIL", f"the Lambda {name} cannot be read", f"{type(exc).__name__}: {str(exc)[:140]}")
        return None
    state, update = config.get("State", "Active"), config.get("LastUpdateStatus", "Successful")
    if state == "Active" and update == "Successful":
        say("PASS", f"the Lambda {name} is Active and its last update succeeded")
    else:
        say("FAIL", f"the Lambda {name} is {state}, last update {update}", str(config.get("LastUpdateStatusReason") or config.get("StateReason") or ""))
    return config


def check_mapping(lam, function, kind):
    mappings = lam.list_event_source_mappings(FunctionName=function).get("EventSourceMappings", [])
    if not mappings:
        say("FAIL", f"{function} has no {kind} event source: nothing will ever trigger it")
        return
    for m in mappings:
        state, result = m.get("State"), m.get("LastProcessingResult", "")
        if state != "Enabled":
            say("WARN" if state in ("Creating", "Updating", "Enabling") else "FAIL", f"the {kind} event source of {function} is {state}")
        elif result and result not in ("OK", "No records processed") and not result.startswith("OK"):
            say("FAIL", f"the {kind} event source of {function} is Enabled but its last result is a problem", result[:200])
        else:
            say("PASS", f"the {kind} event source of {function} is Enabled, last result: {result or 'none yet'}")


def check_queues(sqs, outputs, with_search):
    for key, label, must_be_empty in (("LateDlqUrl", "the late-events dead-letter queue", True), ("StreamFailuresQueueUrl", "the stream-failures queue", True),
                                      ("IndexFailuresQueueUrl", "the index-failures queue", True), ("LateQueueUrl", "the late-events queue", False)):
        if key not in outputs:
            if key != "IndexFailuresQueueUrl" or with_search:
                say("FAIL", f"{label}: the stack has no {key} output")
            continue
        visible, in_flight = queue_depth(sqs, outputs[key])
        if visible == 0 and in_flight == 0:
            say("PASS", f"{label} is empty")
        elif must_be_empty:
            say("FAIL", f"{label} holds {visible + in_flight} message(s) ({visible} waiting, {in_flight} in flight)",
                "messages here mean a batch or an event was given up on" + ("; the index is missing mail: run scripts/reindex.py" if key == "IndexFailuresQueueUrl" else ""))
        else:
            say("WARN", f"{label} holds {visible + in_flight} message(s): still draining (late mail is normal after a replay)")


def check_alarms(cloudwatch):
    alarms = cloudwatch.describe_alarms(AlarmNamePrefix="Week8", StateValue="ALARM").get("MetricAlarms", [])
    if not alarms:
        say("PASS", "no Week8 alarm is in the ALARM state")
    for alarm in alarms:
        serious = "Errors" in alarm["AlarmName"] or "Failures" in alarm["AlarmName"]
        say("FAIL" if serious else "WARN", f"the alarm {alarm['AlarmName']} is in ALARM", str(alarm.get("AlarmDescription", ""))[:140])


def check_search(ctx, outputs, delivered, base):
    endpoint, index = outputs["SearchEndpoint"], outputs.get("SearchIndex", "week8-mail")
    match = ENDPOINT.match(endpoint)
    if not match:
        say("FAIL", f"the SearchEndpoint output is not a public OpenSearch address: {endpoint}")
        return
    name, region = match["name"], match["region"]
    say("INFO", f"the search index is ON: domain {name} ({region}), index {index}")
    try:
        domain = ctx.client("opensearch", region).describe_domain(DomainName=name)["DomainStatus"]
        if domain.get("Processing"):
            say("WARN", f"the domain {name} is processing a configuration change: it may answer slowly or refuse for a while")
        else:
            say("PASS", f"the domain {name} is up and not processing a change")
    except Exception as exc:
        say("FAIL", f"the domain {name} cannot be described", f"{type(exc).__name__}: {str(exc)[:140]}")
    try:
        stream = ctx.client("dynamodb").describe_table(TableName=outputs["MailTableName"])["Table"].get("StreamSpecification", {})
        if stream.get("StreamEnabled") and stream.get("StreamViewType") == "NEW_IMAGE":
            say("PASS", "the mail table writes NEW images to a stream")
        else:
            say("FAIL", "the mail table's stream is not enabled with NEW_IMAGE", str(stream))
    except Exception as exc:
        say("FAIL", "the mail table cannot be described", f"{type(exc).__name__}: {str(exc)[:140]}")
    config = check_function(ctx.client("lambda"), "week8-indexer")
    if config is not None:
        env = config.get("Environment", {}).get("Variables", {})
        if env.get("OPENSEARCH_URL") == endpoint and env.get("OPENSEARCH_INDEX") == index:
            say("PASS", "the Indexer is set to the same domain and index as the stack's outputs")
        else:
            say("FAIL", "the Indexer's OPENSEARCH_URL or OPENSEARCH_INDEX differs from the stack's outputs", str({k: env.get(k) for k in ("OPENSEARCH_URL", "OPENSEARCH_INDEX")}))
    check_mapping(ctx.client("lambda"), "week8-indexer", "DynamoDB-stream")
    try:
        count = SearchClient(endpoint, index, region=region).count()
    except SearchError as exc:
        say("FAIL", "the index cannot be read with YOUR credentials", str(exc)[:200])
        count = None
    if count is None:
        say("WARN", f"the index {index} does not exist yet", "it is created by the Indexer's first write or by scripts/reindex.py")
    elif delivered is not None and count == delivered:
        say("PASS", f"the index holds {count:,} documents: exactly the {delivered:,} delivered messages")
    elif delivered is not None and count < delivered:
        say("WARN", f"the index holds {count:,} documents and the table {delivered:,}: {delivered - count:,} behind", "run scripts/reindex.py to backfill, or wait if a replay is running")
    elif delivered == 0:
        say("FAIL", f"the index {index} holds {count:,} documents but the table is EMPTY: a STALE index left from an earlier deployment",
            f"an index lives in the domain, not in the stack, so it survives a cdk destroy. Delete it, then run this again: python3 scripts/delete_index.py {index} --yes")
    elif delivered is not None:
        say("FAIL", f"the index holds {count:,} documents but the table only {delivered:,}: it has documents the table does not", "scripts/reindex.py --compare shows which")
    status, answer = http_get(f"{base}search?mailbox=user-002&q=invoice&engine=opensearch")
    if status == 200 and answer.get("engine") == "opensearch":
        say("PASS" if answer["total"] else "WARN", f"a search through the Reader on OpenSearch works: {answer['total']:,} match(es) for 'invoice' in user-002"
            + ("" if answer["total"] else " (the index is empty or has none)"))
    else:
        say("FAIL", "a search through the Reader with engine=opensearch does not work", f"{status}: {answer if isinstance(answer, dict) else answer}; "
            "a 503 usually means the Reader cannot reach or may not use the domain: read the week8-reader log")
    status, answer = http_get(f"{base}search?mailbox=user-002&q=invoice&engine=dynamodb")
    if status == 200:
        say("PASS", f"a search through the Reader on DynamoDB works: {answer['count']:,} match(es) for 'invoice' in user-002")
    else:
        say("FAIL", "a search through the Reader with engine=dynamodb does not work", f"{status}: {answer}")


def main(argv=None, client_factory=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stack", default="Week8StreamStack")
    ap.add_argument("--region", default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1")
    ap.add_argument("--api", help="the API's address (default: the stack's ApiEndpoint output)")
    ap.add_argument("--probe", action="store_true", help="also send ONE test email and time it (this writes one message)")
    args = ap.parse_args(argv)
    if client_factory is None:
        try:
            import boto3
        except ImportError:
            sys.exit("this script needs boto3: pip install boto3")
        client_factory = lambda service, region=None: boto3.client(service, region_name=region or args.region)

    class Ctx:
        client = staticmethod(client_factory)
    outputs = check_stack(client_factory("cloudformation"), args.stack)
    if outputs is None:
        print("\nNOT READY: the stack could not be described")
        return 1
    base = (args.api or outputs.get("ApiEndpoint", "")).rstrip("/") + "/"
    if base == "/":
        say("FAIL", "the stack has no ApiEndpoint output and no --api was given")
        return 1
    with_search = "SearchEndpoint" in outputs
    delivered = check_api(base)
    lam = client_factory("lambda")
    for function in ("week8-event-producer", "week8-window-aggregator", "week8-late-data-handler", "week8-reader"):
        check_function(lam, function)
    check_mapping(lam, "week8-window-aggregator", "Kinesis")
    check_mapping(lam, "week8-late-data-handler", "SQS")
    check_queues(client_factory("sqs"), outputs, with_search)
    check_alarms(client_factory("cloudwatch"))
    if with_search:
        check_search(Ctx, outputs, delivered, base)
    else:
        say("INFO", "the search index is OFF in this stack (no SearchEndpoint output): only the baseline was checked")
    if args.probe:
        from watch_search import ApiError, probe_once
        try:
            readable, searchable = probe_once(base, time.time, time.sleep)
            if readable is None:
                say("FAIL", "the probe email never became readable in the inbox within 120 s")
            else:
                say("PASS", f"the probe email was readable in the inbox after {readable:.1f} s")
            if with_search:
                say("PASS" if searchable is not None else "FAIL", f"the probe email was searchable on OpenSearch after {searchable:.1f} s" if searchable is not None else "the probe email never became searchable within 120 s")
        except ApiError as exc:
            say("FAIL", "the probe could not run", str(exc)[:200])
    counts = {s: STATUSES.count(s) for s in ("PASS", "WARN", "FAIL")}
    print(f"\n{counts['PASS']} PASS, {counts['WARN']} WARN, {counts['FAIL']} FAIL: " + ("NOT READY" if counts["FAIL"] else ("READY (read the WARN lines)" if counts["WARN"] else "READY")))
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
