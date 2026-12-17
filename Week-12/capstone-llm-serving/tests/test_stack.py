"""CDK stack tests: synthesize the stack locally (no AWS account, no deploy)
and check the properties the design depends on.

Each variant is synthesized once per test session (a few seconds each).
"""
import functools
import json
import os
import sys
import tempfile

import pytest

cdk = pytest.importorskip("aws_cdk")
from aws_cdk.assertions import Template  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CDK_DIR = os.path.join(ROOT, "cdk")
sys.path.insert(0, CDK_DIR)
from stack import LlmServingStack  # noqa: E402

with open(os.path.join(CDK_DIR, "cdk.json"), encoding="utf-8") as _f:
    BASE_CONTEXT = json.load(_f)["context"]


def build(**context) -> dict:
    app = cdk.App(context=dict(BASE_CONTEXT, **context), outdir=tempfile.mkdtemp(prefix="cdk-test-"))
    stack = LlmServingStack(app, "LlmServingStack", env=cdk.Environment(region="us-east-1"))
    return Template.from_stack(stack).to_json()


@functools.lru_cache(maxsize=None)
def synth(**context) -> dict:
    return build(**context)


def resources(template: dict, kind: str) -> dict:
    return {k: v for k, v in template["Resources"].items() if v["Type"] == kind}


def task_def(template: dict, logical_prefix: str) -> dict:
    return next(v["Properties"] for k, v in resources(template, "AWS::ECS::TaskDefinition").items()
                if k.startswith(logical_prefix))


def env_of(container: dict) -> dict:
    return {e["Name"]: e["Value"] for e in container.get("Environment", [])}


def container(props: dict, name: str) -> dict:
    return next(c for c in props["ContainerDefinitions"] if c["Name"] == name)


def gateway_env(template: dict) -> dict:
    return env_of(container(task_def(template, "GatewayTask"), "Gateway"))


def service(template: dict, logical_prefix: str) -> dict:
    return next(v["Properties"] for k, v in resources(template, "AWS::ECS::Service").items()
                if k.startswith(logical_prefix))


# ---------------------------------------------------------------------------
# GPU variant (default)
# ---------------------------------------------------------------------------
def test_gpu_pool_runs_llama_server_on_a_managed_nvidia_instance():
    t = synth()
    (cp,) = resources(t, "AWS::ECS::CapacityProvider").values()
    req = cp["Properties"]["ManagedInstancesProvider"]["InstanceLaunchTemplate"]["InstanceRequirements"]
    assert req["AllowedInstanceTypes"] == ["g5.xlarge"]
    assert req["AcceleratorTypes"] == ["gpu"] and req["AcceleratorManufacturers"] == ["nvidia"]
    assert req["AcceleratorCount"]["Min"] == 1

    gpu = task_def(t, "GpuInferenceTask")
    assert gpu["RequiresCompatibilities"] == ["MANAGED_INSTANCES"] and gpu["NetworkMode"] == "awsvpc"
    server = container(gpu, "Inference")
    assert server["ResourceRequirements"] == [{"Type": "GPU", "Value": "1"}]
    assert env_of(server)["LLAMA_GPU_LAYERS"] == "99"

    svc = service(t, "GpuInferenceService")
    assert "LaunchType" not in svc                       # placed by the capacity provider, not Fargate
    assert svc["CapacityProviderStrategy"][0]["CapacityProvider"]["Ref"].startswith("GpuCapacityProvider")


def test_gateway_gets_an_exact_share_of_every_pool_and_the_fallback_url():
    t = synth()
    env = gateway_env(t)
    gpu = env_of(container(task_def(t, "GpuInferenceTask"), "Inference"))
    cpu = env_of(container(task_def(t, "InferenceTask"), "Inference"))
    assert env["GATEWAY_COUNT"] == "2"
    # Gateway shares add up to exactly the servers' --parallel: no hidden
    # queue inside llama-server, no idle slot.
    assert int(env["INFERENCE_SLOTS"]) * 2 == int(gpu["LLAMA_PARALLEL"]) * int(env["INFERENCE_SERVERS"])
    assert int(env["FALLBACK_SLOTS"]) * 2 == int(cpu["LLAMA_PARALLEL"]) * int(env["FALLBACK_SERVERS"])
    assert int(env["INFERENCE_CTX_PER_SLOT"]) == int(gpu["LLAMA_CTX"]) // int(gpu["LLAMA_PARALLEL"])
    assert env["INFERENCE_POOL_NAME"] == "gpu" and env["FALLBACK_POOL_NAME"] == "cpu"
    assert ":8081" in json.dumps(env["FALLBACK_URL"]) and ":8080" in json.dumps(env["INFERENCE_URL"])
    assert float(env["FALLBACK_PRIOR_SOLO_TPS"]) > float(env["FALLBACK_PRIOR_DECODE_TPS"]) > 0


def test_the_ui_names_the_model_and_the_pools():
    env = gateway_env(synth())
    assert env["MODEL_NAME"] == "Qwen3.5-2B (Q4_K_M)"
    assert env["INFERENCE_POOL_LABEL"] == "GPU (g5.xlarge)"
    assert env["FALLBACK_POOL_LABEL"] == "CPU fallback (Fargate)"
    assert gateway_env(synth(use_gpu="false"))["INFERENCE_POOL_LABEL"] == "CPU (Fargate)"


def test_debug_routes_follow_the_spec_switch():
    assert gateway_env(synth())["EXPOSE_DEBUG"] == "true"            # redacted, for the TAs
    assert gateway_env(synth(expose_debug="false"))["EXPOSE_DEBUG"] == "false"


def test_cloudfront_sends_the_uis_security_headers_and_redeploys_show_at_once():
    sys.path.insert(0, os.path.join(ROOT, "services", "gateway"))
    from config import UI_CONTENT_SECURITY_POLICY   # what the gateway sends when it serves the UI
    import stack

    t = synth()
    (policy_id, policy), = resources(t, "AWS::CloudFront::ResponseHeadersPolicy").items()
    cfg = policy["Properties"]["ResponseHeadersPolicyConfig"]
    sec = cfg["SecurityHeadersConfig"]
    assert sec["ContentSecurityPolicy"]["ContentSecurityPolicy"] == UI_CONTENT_SECURITY_POLICY
    assert stack.UI_CONTENT_SECURITY_POLICY == UI_CONTENT_SECURITY_POLICY
    assert sec["FrameOptions"]["FrameOption"] == "DENY" and sec["ContentTypeOptions"]["Override"] is True
    assert sec["ReferrerPolicy"]["ReferrerPolicy"] == "no-referrer"
    assert sec["StrictTransportSecurity"]["AccessControlMaxAgeSec"] == 365 * 24 * 3600
    custom = {h["Header"]: h["Value"] for h in cfg["CustomHeadersConfig"]["Items"]}
    assert custom["Cache-Control"] == "no-cache" and "camera=()" in custom["Permissions-Policy"]
    (dist,) = resources(t, "AWS::CloudFront::Distribution").values()
    default = dist["Properties"]["DistributionConfig"]["DefaultCacheBehavior"]
    assert default["ResponseHeadersPolicyId"] == {"Ref": policy_id}
    (deploy,) = [v for v in t["Resources"].values() if v["Type"] == "Custom::CDKBucketDeployment"]
    assert deploy["Properties"]["DistributionPaths"] == ["/*"] and "DistributionId" in deploy["Properties"]


def test_every_break_scenario_deploys_a_valid_stack():
    # scripts/break_scenarios.py deploys the defaults plus only these overrides
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from break_scenarios import SCENARIOS

    templates = {}
    for key, scenario in SCENARIOS.items():
        if scenario["context"]:
            templates[key] = synth(**dict(sorted(scenario["context"].items())))
            assert resources(templates[key], "AWS::ECS::Service"), key
    env = gateway_env(templates["A"])
    assert env["INFERENCE_SLOTS"] == "1" and env["GATEWAY_COUNT"] == "1"   # one slot, one gateway: no hidden queue
    assert int(gateway_env(templates["C"])["REQUEST_DEADLINE_S"]) < 15      # answers before the 15 s ALB


def test_timeouts_nest_so_no_load_balancer_answers_504_first():
    t = synth()
    env = gateway_env(t)
    idle = set()
    for lb in resources(t, "AWS::ElasticLoadBalancingV2::LoadBalancer").values():
        attrs = {a["Key"]: a["Value"] for a in lb["Properties"]["LoadBalancerAttributes"]}
        idle.add(int(attrs["idle_timeout.timeout_seconds"]))
    assert idle == {120}                                         # both ALBs
    assert int(env["REQUEST_DEADLINE_S"]) < 120 and int(env["INFERENCE_READ_TIMEOUT_S"]) < 120
    (dist,) = resources(t, "AWS::CloudFront::Distribution").values()
    alb_origin = next(o for o in dist["Properties"]["DistributionConfig"]["Origins"] if "CustomOriginConfig" in o)
    assert int(env["CDN_DEADLINE_S"]) < alb_origin["CustomOriginConfig"]["OriginReadTimeout"] == 60


def test_a_deadline_longer_than_the_alb_timeout_is_refused_at_synth():
    with pytest.raises(ValueError, match="request_deadline_s"):
        build(request_deadline_s="130")
    with pytest.raises(ValueError, match="inference_read_timeout_s"):
        build(inference_read_timeout_s="120")


def test_every_service_rolls_back_a_failed_deployment():
    t = synth()
    for props in resources(t, "AWS::ECS::Service").values():
        cb = props["Properties"]["DeploymentConfiguration"]["DeploymentCircuitBreaker"]
        assert cb == {"Enable": True, "Rollback": True}
    gpu = service(t, "GpuInferenceService")["DeploymentConfiguration"]
    assert gpu["MinimumHealthyPercent"] == 0 and gpu["MaximumPercent"] == 100   # no second GPU needed


def test_alarms_cover_5xx_slow_first_tokens_dead_pools_and_the_dlq():
    t = synth()
    alarms = resources(t, "AWS::CloudWatch::Alarm")
    names = sorted(k for k in alarms)
    for expected in ("EdgeErrorsAlarm", "GatewayErrorsAlarm", "SlowFirstTokenAlarm", "TelemetryDlqAlarm",
                     "GpuPoolDownAlarm", "CpuPoolDownAlarm"):
        assert any(n.startswith(expected) for n in names), (expected, names)
    for props in alarms.values():
        assert props["Properties"]["AlarmActions"], "every alarm notifies the SNS topic"


def test_inference_is_reachable_only_from_the_gateway():
    t = synth()
    sgs = resources(t, "AWS::EC2::SecurityGroup")
    (internal_sg_id,) = [k for k, v in sgs.items() if "InternalAlb" in v["Properties"]["GroupDescription"]]
    rules = list(sgs[internal_sg_id]["Properties"].get("SecurityGroupIngress", []))
    rules += [v["Properties"] for v in resources(t, "AWS::EC2::SecurityGroupIngress").values()
              if v["Properties"].get("GroupId", {}).get("Fn::GetAtt", [None])[0] == internal_sg_id]
    assert rules and all("CidrIp" not in r for r in rules)
    assert {r["FromPort"] for r in rules} == {8080, 8081}
    assert all(r["SourceSecurityGroupId"]["Fn::GetAtt"][0].startswith("GatewaySg") for r in rules)


def test_redis_is_private_to_the_gateway_and_optional():
    t = synth()
    assert len(resources(t, "AWS::ElastiCache::CacheCluster")) == 1
    assert "REDIS_URL" in gateway_env(t)
    redis_rules = [v["Properties"] for v in resources(t, "AWS::EC2::SecurityGroupIngress").values()
                   if v["Properties"].get("FromPort") == 6379]
    assert len(redis_rules) == 1 and redis_rules[0]["SourceSecurityGroupId"]["Fn::GetAtt"][0].startswith("GatewaySg")
    off = synth(use_redis="false")
    assert not resources(off, "AWS::ElastiCache::CacheCluster") and "REDIS_URL" not in gateway_env(off)


def test_telemetry_retries_only_failed_messages_then_parks_them():
    t = synth()
    queues = resources(t, "AWS::SQS::Queue")
    (main_q,) = [v for k, v in queues.items() if k.startswith("TelemetryQueue")]
    assert main_q["Properties"]["RedrivePolicy"]["maxReceiveCount"] == 3
    (mapping,) = resources(t, "AWS::Lambda::EventSourceMapping").values()
    assert mapping["Properties"]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


# ---------------------------------------------------------------------------
# CPU-only variant (no GPU quota)
# ---------------------------------------------------------------------------
def test_cpu_only_variant_has_one_pool_and_no_gpu():
    t = synth(use_gpu="false")
    assert not resources(t, "AWS::ECS::CapacityProvider")
    env = gateway_env(t)
    assert env["INFERENCE_POOL_NAME"] == "cpu" and "FALLBACK_URL" not in env
    cpu = env_of(container(task_def(t, "InferenceTask"), "Inference"))
    assert int(env["INFERENCE_SLOTS"]) * 2 == int(cpu["LLAMA_PARALLEL"])
    assert cpu["LLAMA_GPU_LAYERS"] == "0"


def test_class_construct_names_and_outputs_are_kept():
    # stack.py is compared with the class stacks: keep their names.
    t = synth()
    ids = list(t["Resources"])
    for prefix in ("Vpc", "Cluster", "InferenceTask", "InferenceService", "InternalAlb", "GatewayTask",
                   "GatewayService", "PublicAlb", "ConversationsTable", "TelemetryQueue", "Dashboard"):
        assert any(i.startswith(prefix) for i in ids), prefix
    for output in ("PublicAlbDns", "ClusterName", "GatewayServiceName", "InferenceServiceName",
                   "DashboardUrl", "UiUrl", "ArtilleryTarget", "CapacityUrl"):
        assert output in t["Outputs"], output


def test_llama_server_runs_without_the_host_prompt_cache():
    # Its 8192 MiB default filled the 8 GB task about 57 MB per prompt, evicted
    # the memory-mapped model and slowed decoding to 0.2 tokens/s on Fargate.
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "services", "inference", "entrypoint.sh"), encoding="utf-8") as f:
        script = f.read()
    assert 'LLAMA_CACHE_RAM="${LLAMA_CACHE_RAM:-0}"' in script
    assert '--cache-ram "${LLAMA_CACHE_RAM}"' in script
