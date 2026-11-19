# Email replay kit

This plays one simulated ***day*** of email into YOUR system, in 5mns, using Artillery. 
Every email keeps its own date. Only the pace of sending is compressed: a day arrives in 5 minutes.

## What is in this folder

| File | What it is |
|---|---|
| emails.csv| The day of email|
| replay.py | Runs the replay (it verifies the file, builds the Artillery config, runs Artillery, summarizes) |
| processor.js | A fallback way of feeding the rows (see Troubleshooting) |
| receiver.py| A stand-in target|

## What your system receives (the contract)

    POST {target}/emails          JSON: message_id, to, from, subject, body, date
    Header X-Received-At          when your server received the email, in the simulated day (ISO 8601, UTC)
    Header X-Replay-Seq           the row number in the file (ignore it)

**X-Received-At is your system's clock.** The replay compresses time, so the wall clock of your computer or of AWS tells you nothing.
`date` is when the sender says it was sent. How your system answers (202, 400, anything) is your design: the replay never retries.

## What is in the mail

Nothing is labeled; recognizing it is part of the job. Expect: mail that arrives within seconds, mail that takes hours, and a few emails sent the
day before; the same email delivered more than once; wrong dates (no timezone, unreadable, far in the future) and two senders whose clocks are
wrong by hours; empty subjects and empty bodies; a few very large bodies (some over 400 KB). The traffic follows a day: quiet at night, busy in
working hours, two newsletter blasts that reach many mailboxes within seconds, and one mailbox that stays silent until the evening.

TAs will give you a new emaisl CSV file and a new yml to replay it with. Expect a lot
of trickery. I instructed TAs to try to hack your design as best they can!!

## Setup, once

You need Python 3 and Node 22.13 or newer (`node --version`). Then install the Artillery version this replay was proven on:

    npm install -g artillery@2.0.33

## Step 1: Replay the email locally (simulate SMTP, no AWS)
Open two terminals.

Terminal A:

    python3 receiver.py --port 9000 --log received.jsonl

Terminal B:

    cd kit
    artillery run replay-5min.yml --target http://localhost:9000

To see what a failing system looks like, restart the receiver with `--fail-every 10` (every tenth email is refused) or `--delay-ms 500` (a slow system).

## Step 2: play it into your deployed system

    artillery run replay-5min.yml --target https://abc123.execute-api.us-east-1.amazonaws.com/prod

Use your stack's URL WITHOUT a trailing slash (it removes one if you type it). 

Your TAs will replay a DIFFERENT day into your running system, in as many minutes they want, and interview you about it. You need not design for any eventuality. If your system cannot handle a certain flow, all you need to do is to recover gracefully.

When it ends you get a list of what your system answered (how many 202, how many 400, any errors). 

Replaying the same day twice into the same deployment delivers every email again: how your system copes is part of the design.

To start clean, redeploy or empty your tables.

## Troubleshooting

- **Every request answered 403**: the URL is wrong.
- **"emails.csv does not match its SHA hash"**: the file was changed or damaged. Get a fresh copy. `shasum -a 256 emails.csv` should produce:
```bash 
d7d9a6df54399a1164d03ee2560abe5fa28b978e59a274105d95c1277c95bc97  emails.csv
```
- **Artillery not found, or Node too old**: see Setup.
- **A Python error "field larger than field limit"** when you read emails.csv yourself: call `csv.field_size_limit(2**31 - 1)` first.
