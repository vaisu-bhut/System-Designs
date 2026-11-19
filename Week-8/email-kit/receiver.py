#!/usr/bin/env python3
"""
A stand-in target for testing the replay. It accepts POST /emails, PRINTS each email on the screen as it arrives, writes a record of it to a log
file (when it arrived, which replay row it was, its message_id, date and the size of its subject and body), and answers 202.
It does nothing else: no inbox, no windows, no judgement. Use it to test the REPLAY, not a student's design.

  python3 receiver.py --port 9000 --log received.jsonl

Each email is printed on one line:  #row  time  the email as JSON.
  #row   the replay's row number (header X-Replay-Seq)
  time   when the email was received in the simulated day (header X-Received-At), as HH:MM:SS
  the JSON is exactly what the replay sent, except that a long body is cut short (--body-chars), because some bodies are 600 KB.

  --body-chars N   show this many characters of each body (default 60); 0 shows the whole body
  --every N        print only every Nth email (for a fast replay that scrolls too quickly to read); the log still has all of them
  --quiet          print nothing; only the log file is written
It can also misbehave on purpose, to show how a replay reports a slow or failing system:
  --delay-ms N     wait this long before answering each email
  --fail-every N   answer every Nth email with HTTP 500
"""
import argparse
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.Lock()                 # protects the log file and the counter
PRINT_QUEUE = queue.Queue(maxsize=5000)  # lines waiting for the screen. A request thread only puts its line here and finishes, so a screen that
                                         # stalls can never hold connections open (that would end in 'too many open files' and refused emails)
SKIPPED = {"n": 0}                       # lines not shown because the screen fell 5,000 lines behind; the log file still has every email


def printer():
    """The only thread that touches the screen."""
    while True:
        line = PRINT_QUEUE.get()
        if line is None:
            return
        if SKIPPED["n"]:
            n, SKIPPED["n"] = SKIPPED["n"], 0
            print("... %d lines not shown: the screen could not keep up (the log file has them all)" % n, flush=True)
        print(line, flush=True)


class Server(ThreadingHTTPServer):
    request_queue_size = 128     # the default of 5 can overflow when a replay sends a burst; 128 is the largest a Mac allows by default


def make_handler(log, delay_ms=0, fail_every=0, body_chars=60, quiet=False, every=1, counter=None):
    counter = counter if counter is not None else {"n": 0}

    def show(headers, body, valid, raw_len, number, status):
        if quiet or (every > 1 and number % every):
            return
        stamp = (headers.get("X-Received-At") or "")[11:19] or time.strftime("%H:%M:%S")
        if not valid:
            text = "(not a JSON object: %d bytes)" % raw_len
        else:
            shown = dict(body)
            text_body = shown.get("body")
            if body_chars > 0 and isinstance(text_body, str) and len(text_body) > body_chars:
                shown["body"] = "%s... (+%d chars)" % (text_body[:body_chars], len(text_body) - body_chars)
            text = json.dumps(shown)
        mark = "" if status == 202 else "   -> answered HTTP %d" % status
        try:
            PRINT_QUEUE.put_nowait("#%s %s %s%s" % (headers.get("X-Replay-Seq") or "-", stamp, text, mark))
        except queue.Full:
            SKIPPED["n"] += 1

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._reply(200, {"status": "ok"})

        def do_POST(self):
            now = time.time()
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                body = json.loads(raw)
                valid = isinstance(body, dict)
            except ValueError:
                body, valid = None, False
            if not valid:
                body = {}
            with LOCK:
                counter["n"] += 1
                number = counter["n"]
                status = 500 if fail_every and number % fail_every == 0 else 202
            line = json.dumps({"t": now, "status": status, "seq": self.headers.get("X-Replay-Seq"), "message_id": body.get("message_id"),
                               "date": body.get("date"), "received_at": self.headers.get("X-Received-At"),
                               "to": body.get("to"), "from": body.get("from"), "has_subject": "subject" in body, "has_body": "body" in body,
                               "subject_len": len(body.get("subject") or ""), "body_len": len(body.get("body") or "")})
            with LOCK:
                log.write(line + "\n")
                log.flush()
            if delay_ms:
                time.sleep(delay_ms / 1000.0)
            self._reply(status, {"status": "accepted" if status == 202 else "error"})
            show(self.headers, body, valid, len(raw), number, status)     # after the answer: a slow screen cannot delay the reply
    return Handler


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=9000)
    p.add_argument("--log", default="received.jsonl")
    p.add_argument("--body-chars", type=int, default=60, help="characters of each body to print (0 = all)")
    p.add_argument("--every", type=int, default=1, help="print only every Nth email")
    p.add_argument("--quiet", action="store_true", help="print nothing")
    p.add_argument("--delay-ms", type=int, default=0, help="wait this long before answering each email (a slow system)")
    p.add_argument("--fail-every", type=int, default=0, help="answer every Nth email with HTTP 500 (a system that refuses mail)")
    a = p.parse_args()
    counter = {"n": 0}
    printing = threading.Thread(target=printer, daemon=True)
    printing.start()
    with open(a.log, "w") as log:
        server = Server(("0.0.0.0", a.port), make_handler(log, a.delay_ms, a.fail_every, a.body_chars, a.quiet, a.every, counter))
        print("receiver listening on port %d, logging to %s (Ctrl-C to stop)" % (a.port, a.log), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    PRINT_QUEUE.put(None)
    printing.join(timeout=10)       # let what is already queued reach the screen, if the screen is reading
    print("\nstopped: %d emails received%s" % (counter["n"], " (%d lines were not shown)" % SKIPPED["n"] if SKIPPED["n"] else ""))


if __name__ == "__main__":
    main()
