# Runbook: deploy, load-test, demo, tear down

Everything for demo day, in order. `scripts/break_scenarios.py` points at
steps 6, 8 and 10. Commands are bash (macOS, Linux, Git Bash on Windows);
step 6 also shows PowerShell.

## Timeline

| When | Steps | Takes | Costs |
|---|---|---|---|
| A day or two before: rehearsal | 1-10, then 12 | about 2 h | about $3 |
| Demo day, 60 min before | 5, 6, 7 | 15-25 min (images are already in ECR from the rehearsal) | |
| 20 min before | 8: calibrate, send the numbers to the TA | 10 min | |
| The presentation | 9 (`presentation/SCRIPT.md`; run sheet in `presentation/DEMO_SCRIPT.md`) | 12 min + 3 min questions | |
| Right after | 12 | 15 min | |

The stack costs about $1.40 an hour plus the ECS Managed Instances fee for the
GPU instance (README, "Deploy"). CPU only with 15 inference tasks
(`-c use_gpu=false -c inference_count=15`, as on 17 December) it is about
$3.13 an hour. Rehearsal plus demo day is well under $20. Never leave it up
overnight.

## 1. Tools

- AWS CLI v2, signed in: `aws sts get-caller-identity` prints your account.
- Node.js 20+, then `npm install -g aws-cdk artillery`.
- Docker running: CDK builds four images on your machine (gateway, model
  fetcher, CPU and CUDA llama-server). The CUDA base image is about 3 GB.
- Python 3.12+ and a virtual environment, from this folder:

```
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

Keep the environment activated for every step: `cdk/cdk.json` runs
`python app.py`, which must be this environment's Python.

## 2. AWS account and GPU quota

```
aws configure get region             # us-east-1 unless you have a reason
aws service-quotas get-service-quota --service-code ec2 --quota-code L-DB2E81BA \
  --query Quota.Value                # "Running On-Demand G and VT instances": need >= 4
```

A g5.xlarge has 4 vCPUs, so the quota must be at least 4. Below that the GPU
service never starts: request an increase (Service Quotas console, takes hours
to days), or deploy the CPU-only variant with `-c use_gpu=false`.

Optional but cheap insurance: Billing > Budgets > a $50 cost budget with an
email alert.

## 3. The model file in S3

The tasks download `models/Qwen3.5-2B-Q4_K_M.gguf` (1,280,835,840 bytes) from
the bucket named by `model_bucket` in `cdk/cdk.json`, the class's bucket:

```
aws s3 ls s3://info7375-models-dinokonstantopoulos/models/Qwen3.5-2B-Q4_K_M.gguf
```

If that lists the file, nothing to do. If it says AccessDenied, put the file
in a bucket of your own and deploy with it:

```
export MODEL_BUCKET=llm-models-$(aws sts get-caller-identity --query Account --output text)
aws s3 mb s3://$MODEL_BUCKET
python scripts/seed.py --file models/Qwen3.5-2B-Q4_K_M.gguf --bucket $MODEL_BUCKET \
  --key models/Qwen3.5-2B-Q4_K_M.gguf
# then add  -c model_bucket=$MODEL_BUCKET  to every cdk command
```

## 4. Test before you spend

```
python -m pytest tests/              # about 3 min: gateway, UI, scripts, stack synthesis
node --test tests/ui/markdown.test.js
```

Both must pass. The stack tests synthesize the GPU, CPU-only and break-scenario
variants without touching AWS.

## 5. Deploy

```
cd cdk
cdk bootstrap                        # once per account and region
cdk deploy                           # GPU pool + CPU fallback
cdk deploy -c use_gpu=false          # or: CPU pool only
cd ..
```

What takes the time on the first deploy:
1. Building and uploading the images: the CUDA image dominates (10-30 min on
   home upload speeds). Later deploys reuse them from ECR.
2. CloudFormation: VPC, NAT gateway, two load balancers, Redis, CloudFront (10-15 min).
3. ECS waits for every service to be stable. The GPU task needs a g5.xlarge
   launched for it, the image pulled, and the model downloaded and loaded (5-10 min).

The outputs printed at the end are what step 6 reads.

## 6. Set the shell variables

```
out() { aws cloudformation describe-stacks --stack-name LlmServingStack \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
export ALB_DNS=$(out PublicAlbDns)
export UI_URL=$(out UiUrl)
export DASHBOARD_URL=$(out DashboardUrl)
export CLUSTER=$(out ClusterName)
export GPU_SERVICE=$(out InferenceServiceName)   # GPU stack; on the CPU-only stack this is the CPU pool
export CPU_SERVICE=$(out FallbackServiceName)    # GPU stack only
echo $ALB_DNS $UI_URL
```

PowerShell:

```powershell
function Get-StackOutput($Key) { aws cloudformation describe-stacks --stack-name LlmServingStack --query "Stacks[0].Outputs[?OutputKey=='$Key'].OutputValue" --output text }
$env:ALB_DNS = Get-StackOutput PublicAlbDns
$env:UI_URL = Get-StackOutput UiUrl
$env:DASHBOARD_URL = Get-StackOutput DashboardUrl
$env:CLUSTER = Get-StackOutput ClusterName
$env:GPU_SERVICE = Get-StackOutput InferenceServiceName
$env:CPU_SERVICE = Get-StackOutput FallbackServiceName
```

## 7. Smoke test

```
curl -s http://$ALB_DNS/health                       # {"status":"ok"}
curl -s http://$ALB_DNS/v1/status | python -m json.tool | grep -E '"(name|state|accepting)"'
curl -s http://$ALB_DNS/v1/chat -H 'content-type: application/json' \
  -d '{"messages":[{"role":"user","content":"Say hello in five words."}],"max_tokens":40}'
```

Both pools should be `"state": "closed"` and `"accepting": true`. Right after
a deploy the GPU pool can still be loading: the CPU pool answers meanwhile,
which is the design working.

Then open `$UI_URL`, ask something, and open the system panel (`Ctrl /`):
both pools Healthy, the answer's footer names the GPU pool. Open
`$DASHBOARD_URL`: after a few requests the time-to-first-token and slots
widgets show data.

## 8. Load tests: calibrate, run, hand over

The TAs run our two Artillery files against the ALB. Their rates must come
from this deployment's measured capacity: containment at half of it,
collapse at three times it.

1. Wait until both pools are Healthy (step 7), so the GPU pool is measured.
2. Calibrate (about 2 min; it rewrites both files and writes the numbers sheet):

   ```
   python scripts/calibrate_load_tests.py --url http://$ALB_DNS --label aws --write
   ```

3. Run containment, wait for the system to go idle, then run collapse:

   ```
   artillery run --target http://$ALB_DNS --output load-test/results/aws-containment.json \
     load-test/load-test-containment.yml | tee load-test/results/aws-containment.txt
   curl -s http://$ALB_DNS/v1/status | python -m json.tool | grep busy    # wait for zeros
   artillery run --target http://$ALB_DNS --output load-test/results/aws-collapse.json \
     load-test/load-test.yml | tee load-test/results/aws-collapse.txt
   python scripts/summarize_artillery.py "load-test/results/aws-*.json" \
     --append load-test/results/numbers-aws.md
   ```

4. Check against `load-test/results/numbers-aws.md`:
   - containment: every request 200;
   - collapse: 200s up to capacity, the rest 429 answered in well under a
     second, **0 5xx and 0 client-side failures** (the summary exits 1 otherwise,
     and its table is now at the end of the numbers sheet);
   - `curl -s http://$ALB_DNS/metrics | grep -E 'gateway_requests_total|requests_deferred'`:
     no 5xx statuses, `requests_deferred` 0 for every pool.
5. Hand over: commit and push `load-test/` (the calibrated files, the numbers
   sheet and the results), and send the TA the ALB URL and
   `load-test/results/numbers-aws.md`.

If containment shows 429s, the files were calibrated against a different
deployment or with a pool down: repeat from 1.

## 9. The demo

The talk is slides only: the words are in `presentation/SCRIPT.md` and the
day's run sheet in `presentation/DEMO_SCRIPT.md`. To show a pool failing (for
a rehearsal, or a question, with the GPU pool deployed), use break scenario G:

```
python scripts/break_scenarios.py run G      # stops the GPU task, then watches the pools
```

It stops the GPU task (ECS starts a replacement by itself) and prints each
pool's state as it changes until the GPU pool is back: usually a few minutes,
while ECS places the replacement and llama-server loads the model again.
Meanwhile the UI keeps answering from the CPU pool. To stop the task from the
ECS console instead, run it with `--no-stop` and it only watches.

## 10. Logs

```
lg() { aws logs describe-log-groups --log-group-name-prefix LlmServingStack \
  --query "logGroups[?contains(logGroupName, '$1')].logGroupName" --output text; }

# every request: status, pool, attempts, tokens, ttft_ms, queue_ms
aws logs tail $(lg GatewayLogs) --since 15m --filter-pattern '{ $.event = "request_complete" }'
# failovers and refusals
aws logs tail $(lg GatewayLogs) --since 15m --filter-pattern '{ $.event = "upstream_error" }'
# model download time per inference task (download_seconds, mb_per_second)
aws logs tail $(lg InferenceLogs) --since 2h --filter-pattern '{ $.event = "download_complete" }'
# llama-server itself, GPU pool
aws logs tail $(lg InferenceLogs) --since 15m --log-stream-name-prefix gpu/
```

## 11. Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `cdk deploy` stops at synthesis with "Set model_bucket" | `cdk.json` has no bucket | step 3 |
| GPU service never reaches a running task; ECS events mention capacity or limits | G/VT quota below 4, or no g5 capacity in that zone | step 2; or `-c gpu_instance_types=g5.xlarge,g6.xlarge`; or `-c use_gpu=false` |
| Inference task stops at once; `download_failed` in its logs | the task cannot read the model bucket | step 3 |
| `/v1/chat` answers 503 `inference_unavailable` | no pool is ready: models still loading after a deploy | wait; `/v1/status` shows each pool's last health check |
| 429s during the containment test | rates from another deployment, or a pool was down while calibrating | step 8 from 1 |
| UI shows an old version | browser cache | hard refresh: each deploy clears CloudFront's cache |
| `cdk` runs the wrong Python on Windows | `python` is the Microsoft Store alias | activate `.venv` first (step 1) |
| Artillery reports `ETIMEDOUT` | the client waited longer than its timeout | the files allow 180 s; check the network you are on |

## 12. Tear down

```
cd cdk && cdk destroy && cd ..
aws cloudformation describe-stacks --stack-name LlmServingStack     # "does not exist" = gone
aws ec2 describe-instances --filters Name=instance-state-name,Values=running \
  --query "Reservations[].Instances[].InstanceType"                 # no g5 left
```

Deleted with the stack: the GPU instance, NAT gateway, load balancers, Redis,
CloudFront, the UI bucket and the log groups. Left on purpose: the CDK
bootstrap stack and its ECR images (cents a month; they make the next deploy
fast). Cost Explorer shows the spend a day later.

## Break scenarios

The class's scenarios, adapted to this stack (`python scripts/break_scenarios.py list`):

| | Scenario | Deploys |
|---|---|---|
| A | Slot exhaustion | CPU only, 1 slot, 1 gateway |
| B | Head-of-line blocking from long prompts | CPU only, 4096-token slots |
| C | ALB idle timeout cuts non-streaming answers | CPU only, 15 s idle timeout, 12 s gateway deadlines |
| D | Safety filter bypass (prompt injection) | defaults |
| E | Scale-out lag (cold start) | defaults |
| F | Thinking mode multiplies tokens per request | `enable_thinking=true` |
| G | GPU pool failure: the CPU fallback takes over | defaults (step 9) |

`show X` prints the steps and what to observe, `deploy X --apply` deploys it,
`run X` drives B, C, D and G. Every deploy is the defaults plus only that
scenario's overrides; `reset --apply` goes back to the defaults.
