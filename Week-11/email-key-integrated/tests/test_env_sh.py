"""
Tests scripts/env.sh (the file you `source` to load the deployed stack's addresses into your shell) in every shell found here: bash and zsh.
A stand-in `aws` command answers for the stack, with and without the search index. It asserts the variables, that a stale value is CLEARED when the
stack no longer has the output, that a value containing '#' survives, and that a missing output is reported rather than left empty.

    python3 tests/test_env_sh.py
"""
import os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "env.sh")
RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append(bool(ok)); print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))

API = "https://4y1y5zyai1.execute-api.us-east-1.amazonaws.com/prod/"
DOMAIN = "https://search-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com"
BASE = {"ApiEndpoint": API, "ReplayTarget": API.rstrip("/"), "DashboardUrl": "https://console.example/cloudwatch/home#dashboards:name=X", "ClickstreamName": "week8-clickstream",
        "MailTableName": "week8-mail", "QuarantineTableName": "week8-quarantine", "WatermarkTableName": "week8-watermarks", "LateQueueUrl": "https://sqs.example/week8-late-events",
        "LateDlqUrl": "https://sqs.example/week8-late-events-dlq", "StreamFailuresQueueUrl": "https://sqs.example/week8-stream-failures"}
SEARCH = {"SearchEndpoint": DOMAIN, "SearchIndex": "week8-mail", "IndexFailuresQueueUrl": "https://sqs.example/week8-index-failures"}

def mock_aws(outputs):
    arms = "\n".join(f"  *\"'{key}'\"*) echo '{value}';;" for key, value in outputs.items())
    return f"aws() {{ echo \"$*\" >> /tmp/env_sh_calls.txt; case \"$*\" in\n{arms}\n  *) echo None;; esac; }}\n"
def run(shell, steps, show, preset="", script=SCRIPT, cwd="/", extra=""):
    """steps: a list of output dicts; the stack is sourced once for each, in the SAME shell, from the folder cwd. preset: shell lines run first (variables
    that other work left in your shell). extra: shell lines run last, whose NAME=value output is returned too. Returns the values after the last."""
    open("/tmp/env_sh_calls.txt", "w").close()
    body = "export OPENSEARCH_INDEX=stale-leftover INDEX_FAILURES_QUEUE=stale-queue\n" + preset + f"cd '{cwd}'\n"
    for outputs in steps:
        body += mock_aws(outputs) + f"source '{script}' > /tmp/env_sh_out.txt\n"
    body += extra + "".join(f"echo \"{n}=${{{n}-UNSET}}\"\n" for n in show)
    done = subprocess.run([shell, "-c", body], capture_output=True, text=True, env={k: v for k, v in os.environ.items() if not k.startswith(("OPENSEARCH", "EMAIL_", "INDEX_"))})
    return dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line), open("/tmp/env_sh_out.txt").read(), done.stderr
calls = lambda: open("/tmp/env_sh_calls.txt").read().splitlines()
NAMES = ["EMAIL_API", "EMAIL_TARGET", "EMAIL_DASHBOARD", "EMAIL_STREAM", "MAIL_TABLE", "QUARANTINE_TABLE", "WATERMARK_TABLE", "LATE_QUEUE", "LATE_DLQ", "FAILURES_QUEUE",
         "OPENSEARCH_URL", "OPENSEARCH_INDEX", "INDEX_FAILURES_QUEUE"]
shells = [s for s in ("bash", "zsh") if shutil.which(s)]
print(f"SHELLS FOUND: {', '.join(shells)}")
for shell in shells:
    print(f"\n{shell.upper()}")
    values, text, err = run(shell, [{**BASE, **SEARCH}], NAMES)
    check("with the search index in the stack, all 13 variables are set to the stack's outputs", all(values[n] != "UNSET" for n in NAMES) and values["EMAIL_API"] == API and values["OPENSEARCH_URL"] == DOMAIN
          and values["OPENSEARCH_INDEX"] == "week8-mail" and values["INDEX_FAILURES_QUEUE"].endswith("week8-index-failures"), str(sum(v != "UNSET" for v in values.values())))
    check("EMAIL_API keeps its trailing slash and EMAIL_TARGET has none (the replay needs it that way)", values["EMAIL_API"].endswith("/") and not values["EMAIL_TARGET"].endswith("/"))
    check("a value containing '#' (the dashboard address) survives whole", values["EMAIL_DASHBOARD"] == BASE["DashboardUrl"], values["EMAIL_DASHBOARD"][-30:])
    check("a stale value from before (OPENSEARCH_INDEX=stale-leftover) is replaced by the stack's", values["OPENSEARCH_INDEX"] == "week8-mail" and "the search index is ON" in text)
    values, text, err = run(shell, [{**BASE, **SEARCH}, BASE], NAMES)
    check("sourced again for a stack WITHOUT the search index: the search variables are CLEARED, not left over", values["OPENSEARCH_URL"] == values["OPENSEARCH_INDEX"] == values["INDEX_FAILURES_QUEUE"] == "UNSET", str({n: values[n] for n in NAMES[-3:]}))
    check("...and it says so, and the baseline variables are still set", "the search index is OFF" in text and "not set: OPENSEARCH_URL" in text and values["EMAIL_API"] == API)
    missing = {k: v for k, v in BASE.items() if k != "MailTableName"}
    values, text, err = run(shell, [missing], NAMES)
    check("an output the stack lacks is REPORTED and its variable is left unset (never an empty string, never the word None)", "not set: MAIL_TABLE (the stack has no MailTableName output)" in text and values["MAIL_TABLE"] == "UNSET")
    check("it prints no error of its own", err.strip() == "", err.strip()[:80])

    print(f"  -- the problem the instructor hit: another project's variables in the same shell --")
    values, text, err = run(shell, [{**BASE, **SEARCH}], NAMES + ["STACK", "REGION"], preset="export STACK=Week6DataStorageStack REGION=eu-west-1\n")
    check("a STACK and a REGION left in your shell by other work (here Week6DataStorageStack and eu-west-1) are IGNORED: every call names Week8StreamStack in us-east-1",
          "loading Week8StreamStack (us-east-1)" in text and calls() and all("--stack-name Week8StreamStack --region us-east-1" in c for c in calls()) and values["EMAIL_API"] == API, f"{len(calls())} calls")
    check("...and they are left EXACTLY as they were (the script never assigns to STACK or REGION)", values["STACK"] == "Week6DataStorageStack" and values["REGION"] == "eu-west-1")
    values, text, err = run(shell, [BASE], NAMES, preset="export WEEK8_STACK=Week8Other WEEK8_REGION=us-west-2\n")
    check("WEEK8_STACK and WEEK8_REGION (set before sourcing) choose another stack and region", "loading Week8Other (us-west-2)" in text and all("--stack-name Week8Other --region us-west-2" in c for c in calls()))
    values, text, err = run(shell, [BASE], ["STACK", "REGION", "_w8_stack", "_w8_loaded"],
                            extra="if type _w8_out >/dev/null 2>&1 || type _w8_load >/dev/null 2>&1 || type out >/dev/null 2>&1 || type load >/dev/null 2>&1; then echo HELPERS=left; else echo HELPERS=gone; fi\n")
    check("it leaves NOTHING behind: no helper function, no temporary variable, and no STACK or REGION of its own", values["HELPERS"] == "gone" and values["STACK"] == values["REGION"] == values["_w8_stack"] == values["_w8_loaded"] == "UNSET")
    spaced = os.path.join(tempfile.mkdtemp(), "Lecture 8", "email sol key", "scripts"); os.makedirs(spaced)
    shutil.copy(SCRIPT, os.path.join(spaced, "env.sh"))
    values, text, err = run(shell, [{**BASE, **SEARCH}], NAMES, script=os.path.join(spaced, "env.sh"), cwd=tempfile.gettempdir())
    check("sourced by its full path from ANOTHER folder, with spaces in the path (like yours): it loads everything", values["EMAIL_API"] == API and values["OPENSEARCH_URL"] == DOMAIN and err.strip() == "")
    values, text, err = run(shell, [{}], NAMES)
    check("a stack that has none of the outputs: it says NOTHING was found, names the stack, and says how to choose another", "NOTHING was found in the stack Week8StreamStack (us-east-1)" in text and "WEEK8_STACK" in text and values["EMAIL_API"] == "UNSET")

print(f"\n{sum(RESULTS)} of {len(RESULTS)} checks passed")
raise SystemExit(0 if all(RESULTS) else 1)
