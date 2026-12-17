# What we send the TAs (final project load tests)

Send this as soon as the final deploy is up, before our talk. Items in
[brackets] are filled in from the morning steps below.

1. **Public URL:** `[PublicAlbDns from load-test/results/aws-outputs.json]`
   CPU only: AWS Fargate, 4 vCPU / 8 GB per inference task, llama.cpp
   `llama-server` b12973, Qwen3.5-2B Q4_K_M. No GPU.
2. **Slots:** 60 (15 inference tasks x 4 llama-server slots; two gateway tasks
   own 30 each).
3. **`measure_throughput.py` output:** `[paste load-test/results/measure-throughput-aws.txt]`
   (its first line must read `Target: http://LlmSer-...elb.amazonaws.com`, not localhost).
4. **Specs** (from `calibrate_load_tests.py --write` on the same deploy):
   - `load-test.yml` (collapse): `duration: 60`, `arrivalCount: [N]` (3 x capacity)
   - `load-test-containment.yml` (containment): `duration: 240`, `arrivalCount: [N]` (0.5 x capacity)
5. **Credentials:** none. `POST /v1/chat` is open; no header needed.
6. **Team:** [names]

The class request (`POST /v1/chat`, `max_tokens` 200, `stream: false`,
Artillery timeout 180 s) is what our gauntlet's `class-*`, `containment` and
`collapse` stages send, so it is tested on every run.

## Morning steps (about 25 minutes)

Run from the `capstone-llm-serving` folder in PowerShell. The stack was torn
down overnight, so the ALB URL is new.

1. Start Docker Desktop and wait until it says it is running. (On the PC it
   was installed per user: `explorer.exe "$env:LOCALAPPDATA\Programs\DockerDesktop\Docker Desktop.exe"`.
   On another machine, start it from the Start menu or Applications. A new
   machine needs the tools in the README's "Demo day from a fresh machine" first.)
2. Deploy with 15 inference tasks (about 10 minutes):
   ```
   cd cdk; cdk deploy --app '..\.venv\Scripts\python.exe app.py' -c use_gpu=false -c model_bucket=info7375-models-vasu -c inference_count=15 --require-approval never --outputs-file ..\load-test\results\aws-outputs.json; cd ..
   ```
3. Set the target and measure. Check the `Target:` line:
   ```
   $env:ALB_DNS = (Get-Content load-test\results\aws-outputs.json | ConvertFrom-Json).LlmServingStack.PublicAlbDns
   .venv\Scripts\python.exe scripts\measure_throughput.py --slots 60 | Tee-Object load-test\results\measure-throughput-aws.txt
   ```
4. Calibrate both Artillery files from the measured capacity:
   ```
   .venv\Scripts\python.exe scripts\calibrate_load_tests.py --url "http://$env:ALB_DNS" --label aws --write
   ```
5. Re-run the class tests on the final deploy (about 12 minutes):
   ```
   .venv\Scripts\python.exe scripts\gauntlet.py --url "http://$env:ALB_DNS" --label final --only class-containment,class-collapse,containment,collapse
   ```
6. Fill in items 1, 3 and 4 above and send.
7. Put the calibrated numbers on the deck: slides 6 and 18 (capacity, seconds
   per answer) and slide 14 (both `arrivalCount`s), and the same numbers in
   `SCRIPT.md`.

Cost: about $3.13/h at 15 tasks. Tear down after class with
`cd cdk; cdk destroy --app '..\.venv\Scripts\python.exe app.py' -c use_gpu=false -c model_bucket=info7375-models-vasu -c inference_count=15 --force`.
