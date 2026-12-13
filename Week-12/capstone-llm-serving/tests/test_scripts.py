"""The demo-day scripts: load-test calibration, the Artillery summary, and
break scenario G's pool watcher. No AWS: the gateway runs against fake
llama-servers, and the cloud rates are predicted from cdk/stack.py."""
import asyncio
import json
import os
import sys
import threading
import time

import pytest
import yaml

from conftest import ROOT

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import break_scenarios  # noqa: E402
import calibrate_load_tests as cal  # noqa: E402
import summarize_artillery  # noqa: E402

LOAD_TEST = os.path.join(ROOT, "load-test")


def ta_request_shape(doc: dict) -> None:
    """What the TAs' runs must send: the class's request, unchanged."""
    assert doc["config"]["http"]["timeout"] == 180
    assert doc["config"]["payload"]["path"] == "prompts.csv"
    (post,) = [step["post"] for step in doc["scenarios"][0]["flow"]]
    assert post["url"] == "/v1/chat"
    body = post["json"]
    assert body["max_tokens"] == 200 and body["stream"] is False and body["user_id"] == "artillery"
    assert body["messages"] == [{"role": "user", "content": "{{ prompt }}"}]


def test_predicted_cloud_rates_put_containment_below_and_collapse_above_capacity():
    pools = cal.predict_pools()
    assert [(p["name"], p["slots"]) for p in pools] == [("gpu", 8), ("cpu", 4)]
    plan = cal.plan(pools, budget_tpm=120000)
    assert plan["capacity_rps"] == pytest.approx(sum(p["rps"] for p in pools))
    assert plan["containment"]["rate"] == pytest.approx(0.5 * plan["capacity_rps"], rel=0.01)
    assert plan["collapse"]["rate"] == pytest.approx(3.0 * plan["capacity_rps"], rel=0.01)
    assert not plan["notes"]
    cpu_only = cal.plan(cal.predict_pools({"use_gpu": "false"}))
    assert [p["name"] for p in cpu_only["pools"]] == ["cpu"]
    # The class measured 0.155 requests/s on this Fargate size; the priors agree
    assert cpu_only["capacity_rps"] == pytest.approx(0.155, rel=0.1)


def test_containment_is_lowered_to_respect_the_per_user_budget():
    pools = cal.predict_pools()
    plan = cal.plan(pools, budget_tpm=6000)     # one user, 6,000 tokens a minute
    assert plan["notes"] and "per-user budget" in plan["notes"][0]
    assert plan["containment"]["tokens_per_min"] == pytest.approx(0.8 * 6000, rel=0.02)


def test_no_accepting_pool_is_an_error_not_a_zero_rate():
    pools = [cal.pool_entry("gpu", 8, 4.0, 2.0, 50, 120, 0, state="unhealthy")]
    with pytest.raises(ValueError):
        cal.plan(pools)


def test_generated_and_committed_artillery_files_keep_the_class_request():
    plan = cal.plan(cal.predict_pools(), 120000)
    for kind in ("containment", "collapse"):
        doc = yaml.safe_load(cal.artillery_yaml(kind, plan, "a test"))
        (phase,) = doc["config"]["phases"]
        assert phase["duration"] == plan[kind]["duration"] and phase["arrivalCount"] == plan[kind]["arrivals"]
        ta_request_shape(doc)
    for name in ("load-test.yml", "load-test-containment.yml"):
        with open(os.path.join(LOAD_TEST, name), encoding="utf-8") as f:
            ta_request_shape(yaml.safe_load(f))
    sheet = cal.numbers_sheet(plan, "a test", None)
    assert "load-test-containment.yml" in sheet and "llamacpp:requests_deferred" in sheet
    # The TAs' form asks for arrivalRate too: only whole numbers run in Artillery 2
    assert "`arrivalRate: 1` for 240 s (240 arrivals, 48% of capacity)" in sheet
    assert "`arrivalRate: 6` for 60 s (360 arrivals, 2.9× capacity)" in sheet
    cpu = cal.plan(cal.predict_pools({"use_gpu": "false"}), 120000)
    cpu_sheet = cal.numbers_sheet(cpu, "cpu", None)       # below 1/s: only arrivalCount can say it
    assert "containment none fits (0.0" in cpu_sheet and "so keep `arrivalCount`" in cpu_sheet
    assert "--target http://$ALB_DNS --output load-test/results/aws-collapse.json load-test/load-test.yml" in sheet
    measured = {"4 at once (all slots busy)": {"ok": 8, "failed": 0, "tokens": 200, "ttft_ms": 300,
                                               "tps": 8.3, "wall": 24.6}}
    local = cal.numbers_sheet(plan, "a test", "http://localhost:8081", measured, "local", "load-test/results/x")
    assert "| 4 at once (all slots busy) | 8 / 0 | 200 | 300 ms | 8.3 | 24.6 |" in local
    assert "--target http://localhost:8081 --output load-test/results/local-containment.json " \
           "load-test/results/x/load-test-containment.yml" in local
    assert "--append load-test/results/numbers-local.md" in local


def test_calibration_measures_a_live_gateway(fake_llama, gateway):
    _, url = fake_llama(slots=2, token_s=0.002)
    gw = gateway({"INFERENCE_URL": url, "INFERENCE_SLOTS": 2, "INFERENCE_POOL_NAME": "gpu"})
    cap, budget, measured = asyncio.run(cal.measure(gw.url))
    plan = cal.plan(cal.pools_from_capacity(cap), budget)
    (pool,) = plan["pools"]
    assert pool["name"] == "gpu" and pool["slots"] == 2 and pool["samples"] > 0
    assert budget == 24000                       # the gateway's default, from /v1/status
    assert plan["collapse"]["arrivals"] > plan["containment"]["arrivals"] / 4 > 0
    phases = list(measured.values())
    assert phases[0]["ok"] == 3 and phases[1]["ok"] == 4 and phases[1]["failed"] == 0


def test_summarize_artillery_separates_answers_refusals_and_failures(tmp_path, monkeypatch):
    report = {"aggregate": {
        "counters": {"http.requests": 10, "http.codes.200": 6, "http.codes.429": 3, "http.codes.503": 1,
                     "errors.ETIMEDOUT": 2},
        "summaries": {"http.response_time.2xx": {"median": 4000, "p95": 9000, "max": 9500},
                      "http.response_time.4xx": {"median": 10, "p95": 30, "max": 40}}}}
    path = tmp_path / "run-a.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    row = summarize_artillery.summarize(str(path))
    assert (row["requests"], row["ok"], row["shed"], row["server_errors"], row["client_failures"]) == (10, 6, 3, 1, 2)
    table = summarize_artillery.table([row])
    assert "| run-a | 10 | 6 | 3 | 0 | 1 | 2 (2 ETIMEDOUT) | 4.0 / 9.0 / 9.5 s | 0.0 / 0.0 / 0.0 s |" in table

    # The command line: a glob, the result added to the numbers sheet, exit 1 on a 5xx
    sheet = tmp_path / "numbers-x.md"
    sheet.write_text("# sheet\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["summarize", str(tmp_path / "run-*.json"), "--append", str(sheet)])
    with pytest.raises(SystemExit) as exc:
        summarize_artillery.main()
    assert exc.value.code == 1
    text = sheet.read_text(encoding="utf-8")
    assert text.startswith("# sheet\n") and "## Results: " in text and "| run-a | 10 | 6 |" in text
    assert "5xx or client-side failures in: run-a" in text


def test_scenario_g_watch_sees_the_gpu_pool_fail_and_come_back(fake_llama, gateway, capsys):
    gpu_fake, gpu = fake_llama(slots=2, token_s=0.002)
    _, cpu = fake_llama(slots=1, token_s=0.002)
    gw = gateway({"INFERENCE_URL": gpu, "INFERENCE_POOL_NAME": "gpu", "INFERENCE_SLOTS": 2,
                  "FALLBACK_URL": cpu, "FALLBACK_POOL_NAME": "cpu", "FALLBACK_SLOTS": 1,
                  "HEALTH_POLL_S": 0.3}, wait_pools_s=1.0)

    def outage():
        time.sleep(1.0)
        gpu_fake.mode = "loading"     # the GPU task is gone: health checks fail
        time.sleep(3.0)
        gpu_fake.mode = "ok"          # its replacement has loaded the model

    threading.Thread(target=outage, daemon=True).start()
    seen = break_scenarios.watch_pools(gw.url, seconds=25, interval=0.3)
    out = capsys.readouterr().out
    assert seen["down_s"] is not None and seen["back_s"] is not None and seen["back_s"] > seen["down_s"]
    assert seen["failed"] == 0
    assert "gpu Down" in out and "gpu Healthy" in out and "cpu Healthy" in out
