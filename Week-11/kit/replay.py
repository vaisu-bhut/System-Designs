#!/usr/bin/env python3
"""
replay.py - plays one simulated day of email into a system, with Artillery.

    python3 replay.py --target https://abc123.execute-api.us-east-1.amazonaws.com/prod --minutes 5
    python3 replay.py --stub --minutes 2          (plays into the stub receiver on this computer: see README.md)

What it does, in order: checks emails.csv against SHA256SUMS; writes the Artillery config for the speed you asked for (one phase per
simulated hour, so the busy hours really are busier); makes sure Artillery is there; removes a trailing slash from the target (a trailing
slash gives a double slash and API Gateway answers 403); runs Artillery and keeps its output in runs/; then lists what your system answered.

Every email keeps its own date. Only the pace of SENDING is compressed. The clock your system must use is the X-Received-At header.
"""
import argparse
import csv
import datetime
import hashlib
import os
import re
import shutil
import subprocess
import sys

csv.field_size_limit(2**31 - 1)      # some bodies are far larger than Python's default 128 KB field limit
HERE = os.path.dirname(os.path.abspath(__file__))
PROVEN_ARTILLERY = "2.0.33"          # the version this replay was proven on (needs Node 22.13 or newer)

SCENARIO = """scenarios:
  - name: "deliver one email"
    flow:
%s      - post:
          url: "/emails"
          headers:
            X-Replay-Seq: "{{ seq }}"
            X-Received-At: "{{ received_at }}"
          json:
            message_id: "{{ message_id }}"
            to: "{{ to }}"
            from: "{{ sender }}"
            subject: "{{ subject }}"
            body: "{{ body }}"
            date: "{{ date }}"
"""
PAYLOAD = ('  payload:\n    path: "emails.csv"\n    order: sequence\n    skipHeader: true\n    cast: false\n'
           '    fields: [seq, message_id, to, sender, subject, body, date, received_at]\n')


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_dataset(folder):
    """Returns (ok, message). A missing SHA256SUMS is a warning, a mismatch is an error."""
    sums = os.path.join(folder, "SHA256SUMS")
    if not os.path.exists(sums):
        return True, "not verified (there is no SHA256SUMS next to emails.csv)"
    expected = next((l.split()[0] for l in open(sums) if l.strip().endswith("emails.csv")), None)
    actual = sha256_file(os.path.join(folder, "emails.csv"))
    if expected is None:
        return True, "not verified (SHA256SUMS has no line for emails.csv)"
    if actual != expected:
        return False, "emails.csv does not match SHA256SUMS (expected %s..., got %s...). It was changed or damaged: get a fresh copy." % (expected[:12], actual[:12])
    return True, "OK (%s...)" % actual[:16]


def hourly_counts(csv_path):
    """How many emails ARRIVE in each of the 24 simulated hours, from the received_at column."""
    counts, day_start = [0] * 24, None
    with open(csv_path, newline="") as f:
        for row in csv.DictReader(f):
            when = datetime.datetime.fromisoformat(row["received_at"])
            if day_start is None:
                day_start = when.replace(hour=0, minute=0, second=0, microsecond=0)
            counts[min(23, int((when - day_start).total_seconds() // 3600))] += 1
    return counts


def build_config(hourly, minutes, counter=False):
    total = max(24, round(minutes * 60))
    durations = [total // 24 + (1 if h < total % 24 else 0) for h in range(24)]
    phases = []
    for h in range(24):
        phases.append('    - name: "sim hour %02d"\n      duration: %d\n      arrivalCount: %d' % (h, durations[h], hourly[h]) if hourly[h]
                      else '    - name: "sim hour %02d (no arrivals)"\n      pause: %d' % (h, durations[h]))
    head = "config:\n  target: \"http://localhost:9000\"   # override with: artillery run FILE --target https://...\n  phases:\n" + "\n".join(phases) + "\n"
    if counter:
        return "# Same replay; rows are handed out by a counter in processor.js.\n%s  processor: \"./processor.js\"\n%s" % (head, SCENARIO % '      - function: "nextEmail"\n')
    return "# One virtual user per row; rows fed in order.\n%s%s%s" % (head, PAYLOAD, SCENARIO % "")


def config_name(minutes, counter):
    return "replay-%gmin%s.yml" % (minutes, "-counter" if counter else "")


def artillery_version():
    """(version, node) or (None, None) if Artillery is not installed."""
    if not shutil.which("artillery"):
        return None, None
    out = subprocess.run(["artillery", "version"], capture_output=True, text=True, timeout=120).stdout
    v, n = re.search(r"Artillery:\s*([0-9][0-9.]*)", out), re.search(r"Node\.js:\s*(v[0-9.]+)", out)
    return (v.group(1) if v else "unknown"), (n.group(1) if n else "unknown")


def parse_summary(text):
    """The counters of the LAST 'Summary report' block of an Artillery run."""
    if "Summary report @" not in text:
        return {}
    counters = {}
    for line in text.split("Summary report @")[-1].splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.\- ]+?):\s+\.{3,}\s+(-?\d+(?:\.\d+)?)\s*$", line)
        if m:
            counters[m.group(1)] = float(m.group(2)) if "." in m.group(2) else int(m.group(2))
    return counters


def describe(counters):
    sent, done, failed = counters.get("vusers.created", 0), counters.get("vusers.completed", 0), counters.get("vusers.failed", 0)
    lines = ["", "WHAT YOUR SYSTEM ANSWERED", "  emails sent by the replay      %d" % sent]
    for key in sorted(k for k in counters if k.startswith("http.codes.")):
        lines.append("  answered with HTTP %-9s   %d" % (key.split(".")[-1], counters[key]))
    for key in sorted(k for k in counters if k.startswith("errors.")):
        lines.append("  %-30s %d" % (key, counters[key]))
    lines.append("  virtual users failed           %d   (completed %d)" % (failed, done))
    lines.append("  Artillery does not retry: an error, a timeout or a refusal means that email was NOT delivered. The replay is fine; look at your system.")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", help="your system's base URL, e.g. https://abc123.execute-api.us-east-1.amazonaws.com/prod")
    p.add_argument("--stub", action="store_true", help="play into the stub receiver: same as --target http://localhost:9000")
    p.add_argument("--minutes", type=float, default=5.0, help="real minutes the simulated day takes (default 5; the graded replay is 5 to 10)")
    p.add_argument("--counter", action="store_true", help="hand rows out with processor.js instead of order: sequence (the fallback)")
    p.add_argument("--dry-run", action="store_true", help="write the config and show the command, but do not run Artillery")
    a = p.parse_args()

    if a.stub:
        a.target = "http://localhost:9000"
    if not a.target:
        p.error("give --target URL (or --stub)")
    target = a.target.strip()
    note = ""
    if target.endswith("/"):
        target, note = target.rstrip("/"), " (removed the trailing slash you typed: it would give a double slash)"
    if not re.match(r"^https?://\S+$", target):
        p.error("the target must start with http:// or https://")

    ok, message = verify_dataset(HERE)
    print("dataset: %s" % message)
    if not ok:
        return 3
    config = config_name(a.minutes, a.counter)
    with open(os.path.join(HERE, config), "w") as f:
        f.write(build_config(hourly_counts(os.path.join(HERE, "emails.csv")), a.minutes, a.counter))
    print("config:  %s  (one simulated day in %g minutes%s)" % (config, max(24, round(a.minutes * 60)) / 60.0, ", rows handed out by processor.js" if a.counter else ""))
    print("target:  %s%s" % (target, note))
    if a.dry_run:
        print("would run: artillery run %s --target %s" % (config, target))
        return 0

    version, node = artillery_version()
    if version is None:
        print("Artillery is not installed. Install the version this replay was proven on (needs Node 22.13 or newer):\n    npm install -g artillery@%s" % PROVEN_ARTILLERY)
        return 2
    print("artillery: %s on node %s%s" % (version, node, "" if version == PROVEN_ARTILLERY else
          "   <-- the replay was proven on %s; yours may work, but if rows arrive twice try --counter" % PROVEN_ARTILLERY))

    os.makedirs(os.path.join(HERE, "runs"), exist_ok=True)
    log_path = os.path.join(HERE, "runs", "%s-%s.txt" % (datetime.datetime.now().strftime("%Y%m%d-%H%M%S"), config[:-4]))
    proc = subprocess.Popen(["artillery", "run", config, "--target", target], cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    text = []
    with open(log_path, "w") as log:
        for line in proc.stdout:
            sys.stdout.write(line)
            log.write(line)
            text.append(line)
    code = proc.wait()
    print(describe(parse_summary("".join(text))))
    print("\nArtillery's full output is saved in %s" % os.path.relpath(log_path, HERE))
    if re.match(r"^https?://(localhost|127\.0\.0\.1)(:|/|$)", target):
        print("To check that the replay itself was faithful:\n    python3 check_replay.py --dir . --received received.jsonl --config %s" % config)
    return code


if __name__ == "__main__":
    sys.exit(main())
