"""INFO7375 capstone: LLM serving stack ("Design Claude").

Architecture:
  Browser   -> CloudFront (HTTPS) -> S3 (chat UI)
                                  -> /v1/*, /metrics, /health -> Public ALB
  Artillery -> Public ALB :80 -> Gateway (FastAPI on Fargate, 2 tasks)
            -> Internal ALB :8080 -> GPU pool: llama-server (CUDA) on
                                     ECS Managed Instances (g5.xlarge, A10G)
            -> Internal ALB :8081 -> CPU pool: llama-server on Fargate
                                     (the class's inference tier, now the fallback)
  State:      DynamoDB (conversations, memory, usage totals)
              ElastiCache Redis (rate limits and cache shared by the gateway tasks)
  Async:      SQS -> Lambda (usage metering, safety audit) -> DLQ after 3 tries
  Operations: CloudWatch dashboard, SLO alarms -> SNS

The gateway owns the queue. It sends each pool exactly as many requests as
the pool has decode slots, predicts every request's wait from service times
it measures live (Little's Law, request by request), and answers 429 with
Retry-After at once when a request could not be served in time, instead of
letting it wait inside llama-server until a load balancer answers 504. Each
request goes to the pool expected to finish it first, so the GPU takes most
traffic and the CPU pool absorbs overflow and GPU failures.

Every value marked SPEC: is a design decision. Override any of them at deploy
time without editing this file, for example:
  cdk deploy -c use_gpu=false -c inference_slots=4
"""
import math
import os
import re

from aws_cdk import (
    Annotations,
    CfnOutput,
    Duration,
    RemovalPolicy,
    Size,
    Stack,
    Tags,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cloudwatch as cw,
    aws_cloudwatch_actions as cw_actions,
    aws_dynamodb as dynamodb,
    aws_ec2 as ec2,
    aws_ecr_assets as ecr_assets,
    aws_ecs as ecs,
    aws_elasticache as elasticache,
    aws_elasticloadbalancingv2 as elbv2,
    aws_lambda as _lambda,
    aws_lambda_event_sources as lambda_events,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
    aws_sns as sns,
    aws_sns_subscriptions as subs,
    aws_sqs as sqs,
)
from constructs import Construct

# Explicit mapping: CDK construct name -> services/ directory.
SERVICE_DIRS = {
    "Gateway": "gateway",
    "Inference": "inference",
    "ModelFetcher": "model_fetcher",
    "TelemetryLambda": "telemetry_lambda",
    "Ui": "ui",
}
SERVICES_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "services")

METRIC_NAMESPACE = "INFO7375/LLM"

# One llama.cpp build everywhere (laptop, CPU pool, GPU pool): the build the
# class pinned, so measurements carry over between environments.
LLAMA_CPP_BUILD = "b12973"
CPU_IMAGE = "ghcr.io/ggml-org/llama.cpp:server-" + LLAMA_CPP_BUILD
GPU_IMAGE = "ghcr.io/ggml-org/llama.cpp:server-cuda-" + LLAMA_CPP_BUILD

# CloudFront waits at most 60 s for bytes from the ALB (the hard limit
# without a quota increase); JSON answers through CloudFront end before it.
CLOUDFRONT_READ_TIMEOUT_S = 60
CDN_DEADLINE_S = 50

# The chat UI's Content-Security-Policy, sent by CloudFront. The same policy
# the gateway sends when it serves the UI itself (services/gateway/config.py;
# tests/test_stack.py keeps the two equal): only the UI's own scripts and
# styles run, and it talks only to its own origin.
UI_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def model_label(model_key: str) -> str:
    """'models/Qwen3.5-2B-Q4_K_M.gguf' -> 'Qwen3.5-2B (Q4_K_M)', for the UI."""
    name = re.sub(r"\.gguf$", "", os.path.basename(model_key), flags=re.IGNORECASE)
    m = re.match(r"(.+)-((?:I?Q|BF|F)\d\w*)$", name, flags=re.IGNORECASE)
    return "{} ({})".format(m.group(1), m.group(2)) if m else name

# First guesses for the gateway's service-time model, per pool. The gateway
# replaces them with measurements from llama-server's own timings within a
# few requests, so they only matter for the first minute.
#   solo_tps:   output tokens/s for one request running alone
#   contention: per-request slowdown per extra concurrent request; with n
#               requests running, each gets solo / (1 + contention * (n - 1))
#   prefill_tps: prompt tokens/s
# CPU numbers: the class measured 31 tokens/s in total with 4 slots on a
# 4 vCPU Fargate task (7.75 each); about 15 alone.
PRIORS = {
    "gpu": {"solo_tps": 120.0, "contention": 0.20, "prefill_tps": 2000.0},
    "cpu": {"solo_tps": 15.0, "contention": 0.31, "prefill_tps": 50.0},
}

# SPEC defaults. Each one can be overridden with -c name=value.
DEFAULTS = {
    # Compute mode
    "use_gpu": "true",                   # SPEC: true = GPU pool + CPU fallback pool | false = CPU pool only
    # GPU pool: llama-server (CUDA) on ECS Managed Instances
    "gpu_instance_types": "g5.xlarge",   # SPEC: A10G 24 GB, ~$1.01/hr + Managed Instances fee. Comma list allows alternatives
    "gpu_count": "1",                    # SPEC: GPU tasks, one per instance (quota: 4 vCPUs each)
    "gpu_task_cpu": "2048",              # SPEC: vCPU units; the model runs on the GPU
    "gpu_task_memory": "8192",           # SPEC: MiB of host RAM (g5.xlarge has 16 GiB)
    "gpu_slots": "8",                    # SPEC: --parallel on the GPU (continuous batching)
    "gpu_ctx": "32768",                  # SPEC: total --ctx-size, SPLIT across slots (4096 each)
    # CPU pool: the class's Fargate inference tier (the fallback when use_gpu=true)
    "inference_cpu": "4096",             # SPEC: Fargate vCPU units (4096 = 4 vCPU)
    "inference_memory": "8192",          # SPEC: MiB. Model + KV cache must fit.
    "inference_count": "1",              # SPEC: number of CPU inference tasks
    "inference_slots": "4",              # SPEC: llama-server --parallel (decode slots)
    "inference_ctx": "8192",             # SPEC: total --ctx-size, SPLIT across slots
    "inference_threads": "4",            # SPEC: --threads, usually = vCPU count
    # Gateway tier sizing and behavior
    "gateway_cpu": "512",                # SPEC
    "gateway_memory": "1024",            # SPEC
    "gateway_count": "2",                # SPEC: fixed; each task gets 1/N of every pool's slots
    "queue_max_wait_s": "30",            # SPEC: longest a request may wait for a slot
    "request_deadline_s": "100",         # SPEC: JSON answers end by then (< alb_idle_timeout_s)
    "inference_read_timeout_s": "90",    # SPEC: max silence between upstream chunks (< alb_idle_timeout_s)
    "safety_mode": "input_output",       # SPEC: off | input | input_output
    "enable_thinking": "false",          # SPEC: Qwen3.5 thinking mode
    "rate_limit_tpm": "120000",          # SPEC: tokens per minute per user (fairness is the queue's job)
    "rate_limit_burst": "20000",         # SPEC: burst token capacity
    "max_tokens_cap": "1024",            # SPEC: max output tokens per request
    "use_redis": "true",                 # SPEC: share rate limits and cache across gateway tasks
    "expose_debug": "true",              # SPEC: /debug/* routes (redacted: no other users' requests, no internal addresses)
    # Network / lifecycle / operations
    "alb_idle_timeout_s": "120",         # SPEC: applies to BOTH ALBs
    "health_grace_s": "300",             # SPEC: seconds before ECS trusts health checks
    "alarm_email": "",                   # SPEC: SNS email for SLO alarms (empty: none)
}


class LlmServingStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        def ctx(name: str) -> str:
            value = self.node.try_get_context(name)
            return str(value) if value is not None else DEFAULTS[name]

        def ctx_int(name: str) -> int:
            return int(ctx(name))

        def ctx_bool(name: str) -> bool:
            return ctx(name).lower() == "true"

        use_gpu = ctx_bool("use_gpu")
        use_redis = ctx_bool("use_redis")
        model_bucket_name = self.node.try_get_context("model_bucket")
        model_key = self.node.try_get_context("model_key")
        if not model_bucket_name or model_bucket_name.startswith("REPLACE"):
            raise ValueError(
                "Set model_bucket in cdk.json or pass -c model_bucket=NAME "
                "(upload the model with scripts/seed.py)."
            )
        if not model_key:
            raise ValueError("Set model_key in cdk.json or pass -c model_key=models/NAME.gguf")

        # Timeouts must nest, or a load balancer answers 504 before the
        # gateway can answer anything better (Week 12, Scenario C).
        idle_s = ctx_int("alb_idle_timeout_s")
        for name in ("request_deadline_s", "inference_read_timeout_s"):
            if ctx_int(name) >= idle_s:
                raise ValueError(
                    "{} ({}) must be below alb_idle_timeout_s ({}): the ALB closes a "
                    "connection that sends no bytes for that long".format(name, ctx_int(name), idle_s)
                )
        if use_gpu:
            Annotations.of(self).add_warning(
                "use_gpu=true needs the EC2 quota 'Running On-Demand G and VT instances' of at "
                "least {} vCPUs in this region. Without it the GPU service cannot start: deploy "
                "with -c use_gpu=false instead.".format(4 * ctx_int("gpu_count"))
            )
        Tags.of(self).add("project", "info7375-design-claude")

        # ------------------------------------------------------------------
        # Network
        # ------------------------------------------------------------------
        vpc = ec2.Vpc(self, "Vpc", max_azs=2, nat_gateways=1)
        # Free gateway endpoints: model downloads from S3, image layers (ECR
        # stores them in S3) and DynamoDB calls skip the NAT gateway.
        vpc.add_gateway_endpoint("S3Endpoint", service=ec2.GatewayVpcEndpointAwsService.S3)
        vpc.add_gateway_endpoint("DynamoDbEndpoint", service=ec2.GatewayVpcEndpointAwsService.DYNAMODB)
        cluster = ecs.Cluster(
            self, "Cluster", vpc=vpc, container_insights_v2=ecs.ContainerInsights.ENABLED
        )

        x86 = ecs.RuntimePlatform(
            cpu_architecture=ecs.CpuArchitecture.X86_64,
            operating_system_family=ecs.OperatingSystemFamily.LINUX,
        )

        def image_for(service: str, build_args: dict = None) -> ecs.ContainerImage:
            return ecs.ContainerImage.from_asset(
                os.path.join(SERVICES_ROOT, SERVICE_DIRS[service]),
                platform=ecr_assets.Platform.LINUX_AMD64,
                build_args=build_args or {},
            )

        def log_group(name: str) -> logs.LogGroup:
            return logs.LogGroup(
                self,
                name + "Logs",
                retention=logs.RetentionDays.ONE_WEEK,
                removal_policy=RemovalPolicy.DESTROY,
            )

        idle_timeout = Duration.seconds(idle_s)
        breaker = ecs.DeploymentCircuitBreaker(enable=True, rollback=True)

        # ------------------------------------------------------------------
        # State & Async Telemetry (Week 5 & 6: DynamoDB + SQS -> Lambda)
        # ------------------------------------------------------------------
        conversations_table = dynamodb.Table(
            self,
            "ConversationsTable",
            partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
        )

        telemetry_dlq = sqs.Queue(
            self,
            "TelemetryDlq",
            retention_period=Duration.days(4),
            removal_policy=RemovalPolicy.DESTROY,
        )
        telemetry_queue = sqs.Queue(
            self,
            "TelemetryQueue",
            retention_period=Duration.days(1),
            # At least 6x the Lambda timeout, so a slow batch is not handed
            # to a second consumer while the first is still working on it.
            visibility_timeout=Duration.seconds(90),
            dead_letter_queue=sqs.DeadLetterQueue(max_receive_count=3, queue=telemetry_dlq),
            removal_policy=RemovalPolicy.DESTROY,
        )

        telemetry_fn = _lambda.Function(
            self,
            "TelemetryConsumer",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=_lambda.Code.from_asset(os.path.join(SERVICES_ROOT, SERVICE_DIRS["TelemetryLambda"])),
            environment={"CONVERSATIONS_TABLE": conversations_table.table_name},
            timeout=Duration.seconds(15),
        )
        conversations_table.grant_read_write_data(telemetry_fn)
        telemetry_fn.add_event_source(
            lambda_events.SqsEventSource(telemetry_queue, batch_size=10, report_batch_item_failures=True)
        )

        # ------------------------------------------------------------------
        # Inference tier: ModelFetcher (init) + llama-server, in two pools
        # ------------------------------------------------------------------
        model_bucket = s3.Bucket.from_bucket_name(self, "ModelBucket", model_bucket_name)
        inf_logs = log_group("Inference")
        internal_alb = elbv2.ApplicationLoadBalancer(
            self,
            "InternalAlb",
            vpc=vpc,
            internet_facing=False,
            idle_timeout=idle_timeout,
        )

        def add_model_and_server(task: ecs.TaskDefinition, prefix: str, *, slots: int, ctx_size: int,
                                 threads: int, gpu: bool) -> None:
            """ModelFetcher copies the GGUF from S3 to a task volume, then
            llama-server starts (container dependency SUCCESS)."""
            task.add_volume(name="models")
            model_bucket.grant_read(task.task_role)
            fetcher = task.add_container(
                "ModelFetcher",
                image=image_for("ModelFetcher"),
                essential=False,
                environment={
                    "MODEL_BUCKET": model_bucket_name,
                    "MODEL_KEY": model_key,
                    "MODEL_PATH": "/models/model.gguf",
                },
                logging=ecs.LogDrivers.aws_logs(stream_prefix=prefix + "-fetcher", log_group=inf_logs),
            )
            fetcher.add_mount_points(
                ecs.MountPoint(container_path="/models", source_volume="models", read_only=False)
            )
            server = task.add_container(
                "Inference",
                image=image_for("Inference", build_args={"BASE_IMAGE": GPU_IMAGE if gpu else CPU_IMAGE}),
                essential=True,
                gpu_count=1 if gpu else None,
                environment={
                    "MODEL_PATH": "/models/model.gguf",
                    "LLAMA_PARALLEL": str(slots),
                    "LLAMA_CTX": str(ctx_size),
                    "LLAMA_THREADS": str(threads),
                    "LLAMA_PORT": "8080",
                    "LLAMA_GPU_LAYERS": "99" if gpu else "0",
                },
                port_mappings=[ecs.PortMapping(container_port=8080)],
                logging=ecs.LogDrivers.aws_logs(stream_prefix=prefix, log_group=inf_logs),
            )
            server.add_mount_points(
                ecs.MountPoint(container_path="/models", source_volume="models", read_only=True)
            )
            server.add_container_dependencies(
                ecs.ContainerDependency(container=fetcher, condition=ecs.ContainerDependencyCondition.SUCCESS)
            )

        def expose(service: ecs.BaseService, port: int, listener_id: str,
                   targets_id: str) -> elbv2.ApplicationTargetGroup:
            """One internal-ALB listener per pool: the gateway addresses pools by port."""
            listener = internal_alb.add_listener(
                listener_id, port=port, protocol=elbv2.ApplicationProtocol.HTTP, open=False
            )
            tg = listener.add_targets(
                targets_id,
                port=8080,
                protocol=elbv2.ApplicationProtocol.HTTP,
                targets=[service.load_balancer_target(container_name="Inference", container_port=8080)],
                health_check=elbv2.HealthCheck(
                    path="/health",
                    interval=Duration.seconds(10),
                    timeout=Duration.seconds(5),
                    healthy_threshold_count=2,
                    unhealthy_threshold_count=2,
                ),
                deregistration_delay=Duration.seconds(30),
            )
            tg.set_attribute("load_balancing.algorithm.type", "least_outstanding_requests")
            return tg

        # CPU pool on Fargate: the class's inference tier.
        cpu_slots = ctx_int("inference_slots")
        cpu_sg = ec2.SecurityGroup(
            self, "InferenceSg", vpc=vpc, description="CPU inference tasks", allow_all_outbound=True
        )
        cpu_task = ecs.FargateTaskDefinition(
            self,
            "InferenceTask",
            cpu=ctx_int("inference_cpu"),
            memory_limit_mib=ctx_int("inference_memory"),
            runtime_platform=x86,
        )
        add_model_and_server(cpu_task, "cpu", slots=cpu_slots, ctx_size=ctx_int("inference_ctx"),
                             threads=ctx_int("inference_threads"), gpu=False)
        cpu_service = ecs.FargateService(
            self,
            "InferenceService",
            cluster=cluster,
            task_definition=cpu_task,
            desired_count=ctx_int("inference_count"),
            security_groups=[cpu_sg],
            enable_execute_command=True,
            health_check_grace_period=Duration.seconds(ctx_int("health_grace_s")),
            circuit_breaker=breaker,
            min_healthy_percent=100,
            max_healthy_percent=200,
        )
        cpu_pool = {
            "name": "cpu",
            "label": "CPU fallback (Fargate)" if use_gpu else "CPU (Fargate)",   # shown in the UI
            "service": cpu_service,
            "slots": cpu_slots * ctx_int("inference_count"),
            "servers": ctx_int("inference_count"),
            "ctx_per_slot": ctx_int("inference_ctx") // cpu_slots,
            "per_server_slots": cpu_slots,
            "priors": PRIORS["cpu"],
        }

        if use_gpu:
            # GPU pool on ECS Managed Instances: AWS launches, patches and
            # retires the GPU instances (NVIDIA drivers included); we only
            # say what the instance must have.
            gpu_slots = ctx_int("gpu_slots")
            gpu_types = [t.strip() for t in ctx("gpu_instance_types").split(",") if t.strip()]
            gpu_instance_sg = ec2.SecurityGroup(
                self, "GpuInstanceSg", vpc=vpc, description="GPU instances", allow_all_outbound=True
            )
            gpu_capacity = ecs.ManagedInstancesCapacityProvider(
                self,
                "GpuCapacityProvider",
                subnets=vpc.private_subnets,
                security_groups=[gpu_instance_sg],
                instance_requirements=ec2.InstanceRequirementsConfig(
                    v_cpu_count_min=math.ceil(ctx_int("gpu_task_cpu") / 1024),
                    memory_min=Size.mebibytes(ctx_int("gpu_task_memory")),
                    accelerator_types=[ec2.AcceleratorType.GPU],
                    accelerator_manufacturers=[ec2.AcceleratorManufacturer.NVIDIA],
                    accelerator_count_min=1,
                    allowed_instance_types=gpu_types,
                ),
                propagate_tags=ecs.PropagateManagedInstancesTags.CAPACITY_PROVIDER,
            )
            cluster.add_managed_instances_capacity_provider(gpu_capacity)
            gpu_sg = ec2.SecurityGroup(
                self, "GpuInferenceSg", vpc=vpc, description="GPU inference tasks", allow_all_outbound=True
            )
            gpu_task = ecs.TaskDefinition(
                self,
                "GpuInferenceTask",
                compatibility=ecs.Compatibility.MANAGED_INSTANCES,
                network_mode=ecs.NetworkMode.AWS_VPC,
                cpu=ctx("gpu_task_cpu"),
                memory_mib=ctx("gpu_task_memory"),
            )
            add_model_and_server(gpu_task, "gpu", slots=gpu_slots, ctx_size=ctx_int("gpu_ctx"),
                                 threads=max(1, ctx_int("gpu_task_cpu") // 1024), gpu=True)
            gpu_service = ecs.FargateService(
                self,
                "GpuInferenceService",
                cluster=cluster,
                task_definition=gpu_task,
                desired_count=ctx_int("gpu_count"),
                security_groups=[gpu_sg],
                enable_execute_command=False,   # not needed on Managed Instances; logs suffice
                health_check_grace_period=Duration.seconds(ctx_int("health_grace_s")),
                circuit_breaker=breaker,
                capacity_provider_strategies=[
                    ecs.CapacityProviderStrategy(capacity_provider=gpu_capacity.capacity_provider_name, weight=1)
                ],
                # Replace GPU tasks in place: a rolling update would need a
                # second GPU instance (and quota) for a few minutes. The CPU
                # pool serves while the GPU task restarts.
                min_healthy_percent=0,
                max_healthy_percent=100,
            )
            primary = {
                "name": "gpu",
                "label": "GPU ({})".format(" / ".join(gpu_types)),
                "service": gpu_service,
                "slots": gpu_slots * ctx_int("gpu_count"),
                "servers": ctx_int("gpu_count"),
                "ctx_per_slot": ctx_int("gpu_ctx") // gpu_slots,
                "per_server_slots": gpu_slots,
                "priors": PRIORS["gpu"],
            }
            fallback = cpu_pool
        else:
            primary, fallback = cpu_pool, None

        primary["tg"] = expose(primary["service"], 8080, "InferenceListener", "InferenceTargets")
        if fallback:
            fallback["tg"] = expose(fallback["service"], 8081, "FallbackListener", "FallbackTargets")

        # ------------------------------------------------------------------
        # Gateway tier (DynamoDB / SQS / Redis permissions)
        # ------------------------------------------------------------------
        gateway_count = ctx_int("gateway_count")

        def share(pool: dict) -> int:
            """Slots of a pool each gateway task may use. Fixed task count on
            purpose: autoscaling the gateway would break this arithmetic."""
            per_task = pool["slots"] // gateway_count
            if per_task < 1 or pool["slots"] % gateway_count:
                Annotations.of(self).add_warning(
                    "{} pool: {} slots do not split evenly over {} gateway tasks".format(
                        pool["name"], pool["slots"], gateway_count))
            return max(1, per_task)

        def pool_env(prefix: str, pool: dict, port: int) -> dict:
            p = pool["priors"]
            n = pool["per_server_slots"]
            full_tps = p["solo_tps"] / (1 + p["contention"] * (n - 1))
            return {
                prefix + "_URL": "http://{}:{}".format(internal_alb.load_balancer_dns_name, port),
                prefix + "_POOL_NAME": pool["name"],
                prefix + "_POOL_LABEL": pool["label"],
                prefix + "_SLOTS": str(share(pool)),
                prefix + "_SERVERS": str(pool["servers"]),
                prefix + "_CTX_PER_SLOT": str(pool["ctx_per_slot"]),
                prefix + "_PRIOR_SOLO_TPS": "{:.2f}".format(p["solo_tps"]),
                prefix + "_PRIOR_DECODE_TPS": "{:.2f}".format(full_tps),
                prefix + "_PRIOR_PREFILL_TPS": "{:.0f}".format(p["prefill_tps"]),
            }

        gw_sg = ec2.SecurityGroup(
            self, "GatewaySg", vpc=vpc, description="Gateway tasks", allow_all_outbound=True
        )
        gw_env = {
            "INFERENCE_READ_TIMEOUT_S": ctx("inference_read_timeout_s"),
            "REQUEST_DEADLINE_S": ctx("request_deadline_s"),
            "CDN_DEADLINE_S": str(CDN_DEADLINE_S),
            "QUEUE_MAX_WAIT_S": ctx("queue_max_wait_s"),
            "GATEWAY_COUNT": str(gateway_count),
            "SAFETY_MODE": ctx("safety_mode"),
            "ENABLE_THINKING": ctx("enable_thinking"),
            "METRIC_NAMESPACE": METRIC_NAMESPACE,
            "EMIT_METRICS": "true",
            "EXPOSE_DEBUG": ctx("expose_debug"),
            "CACHE_MODE": "opt_in",
            "RATE_LIMIT_TPM": ctx("rate_limit_tpm"),
            "RATE_LIMIT_BURST": ctx("rate_limit_burst"),
            "MAX_TOKENS_CAP": ctx("max_tokens_cap"),
            "CONVERSATIONS_TABLE": conversations_table.table_name,
            "TELEMETRY_QUEUE_URL": telemetry_queue.queue_url,
            "MODEL_NAME": model_label(model_key),
        }
        gw_env.update(pool_env("INFERENCE", primary, 8080))
        if fallback:
            gw_env.update(pool_env("FALLBACK", fallback, 8081))

        if use_redis:
            # Two gateway tasks with local token buckets would give each user
            # twice the limit (the Week 3 per-worker state problem). Redis
            # makes them one. If Redis fails, the gateway falls back to local.
            redis_sg = ec2.SecurityGroup(
                self, "RedisSg", vpc=vpc, description="Redis for the gateway", allow_all_outbound=False
            )
            redis_sg.add_ingress_rule(gw_sg, ec2.Port.tcp(6379), "Gateway to Redis")
            redis_subnets = elasticache.CfnSubnetGroup(
                self,
                "RedisSubnets",
                description="Private subnets for the gateway's Redis",
                subnet_ids=[subnet.subnet_id for subnet in vpc.private_subnets],
            )
            redis = elasticache.CfnCacheCluster(
                self,
                "Redis",
                engine="redis",
                cache_node_type="cache.t4g.micro",
                num_cache_nodes=1,
                cache_subnet_group_name=redis_subnets.ref,
                vpc_security_group_ids=[redis_sg.security_group_id],
            )
            gw_env["REDIS_URL"] = "redis://{}:{}".format(
                redis.attr_redis_endpoint_address, redis.attr_redis_endpoint_port
            )

        gw_task = ecs.FargateTaskDefinition(
            self,
            "GatewayTask",
            cpu=ctx_int("gateway_cpu"),
            memory_limit_mib=ctx_int("gateway_memory"),
            runtime_platform=x86,
        )
        conversations_table.grant_read_write_data(gw_task.task_role)
        telemetry_queue.grant_send_messages(gw_task.task_role)

        gw_task.add_container(
            "Gateway",
            image=image_for("Gateway"),
            essential=True,
            environment=gw_env,
            port_mappings=[ecs.PortMapping(container_port=8000)],
            logging=ecs.LogDrivers.aws_logs(stream_prefix="gateway", log_group=log_group("Gateway")),
        )
        gw_service = ecs.FargateService(
            self,
            "GatewayService",
            cluster=cluster,
            task_definition=gw_task,
            desired_count=gateway_count,
            security_groups=[gw_sg],
            enable_execute_command=True,
            health_check_grace_period=Duration.seconds(60),
            circuit_breaker=breaker,
            min_healthy_percent=100,
            max_healthy_percent=200,
        )

        internal_alb.connections.allow_from(gw_sg, ec2.Port.tcp(8080), "Gateway to primary pool")
        if fallback:
            internal_alb.connections.allow_from(gw_sg, ec2.Port.tcp(8081), "Gateway to fallback pool")

        public_alb = elbv2.ApplicationLoadBalancer(
            self,
            "PublicAlb",
            vpc=vpc,
            internet_facing=True,
            idle_timeout=idle_timeout,
        )
        public_listener = public_alb.add_listener(
            "PublicListener", port=80, protocol=elbv2.ApplicationProtocol.HTTP, open=True
        )
        gw_tg = public_listener.add_targets(
            "GatewayTargets",
            port=8000,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[gw_service.load_balancer_target(container_name="Gateway", container_port=8000)],
            # /health is liveness only: a gateway with no inference behind it
            # must stay in service to answer 503 + Retry-After itself.
            health_check=elbv2.HealthCheck(
                path="/health", interval=Duration.seconds(10), healthy_threshold_count=2
            ),
            deregistration_delay=Duration.seconds(30),
        )
        gw_tg.set_attribute("load_balancing.algorithm.type", "least_outstanding_requests")

        # ------------------------------------------------------------------
        # Edge UI (Week 7: S3 + CloudFront routing API calls to Public ALB)
        # ------------------------------------------------------------------
        ui_bucket = s3.Bucket(
            self,
            "UiBucket",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
        )
        # The browser's half of the UI's security: the same headers the
        # gateway sends when it serves the UI (CSP, no framing, no sniffing,
        # no referrer, HTTPS only). no-cache: browsers revalidate (ETag), so
        # a redeployed UI shows at once.
        ui_headers = cloudfront.ResponseHeadersPolicy(
            self,
            "UiSecurityHeaders",
            comment="Chat UI security headers",
            security_headers_behavior=cloudfront.ResponseSecurityHeadersBehavior(
                content_security_policy=cloudfront.ResponseHeadersContentSecurityPolicy(
                    content_security_policy=UI_CONTENT_SECURITY_POLICY, override=True
                ),
                content_type_options=cloudfront.ResponseHeadersContentTypeOptions(override=True),
                frame_options=cloudfront.ResponseHeadersFrameOptions(
                    frame_option=cloudfront.HeadersFrameOption.DENY, override=True
                ),
                referrer_policy=cloudfront.ResponseHeadersReferrerPolicy(
                    referrer_policy=cloudfront.HeadersReferrerPolicy.NO_REFERRER, override=True
                ),
                strict_transport_security=cloudfront.ResponseHeadersStrictTransportSecurity(
                    access_control_max_age=Duration.days(365), include_subdomains=True, override=True
                ),
            ),
            custom_headers_behavior=cloudfront.ResponseCustomHeadersBehavior(
                custom_headers=[
                    cloudfront.ResponseCustomHeader(
                        header="Permissions-Policy", value="camera=(), microphone=(), geolocation=()", override=True
                    ),
                    cloudfront.ResponseCustomHeader(header="Cache-Control", value="no-cache", override=True),
                ]
            ),
        )

        alb_origin = origins.HttpOrigin(
            public_alb.load_balancer_dns_name,
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTP_ONLY,
            read_timeout=Duration.seconds(CLOUDFRONT_READ_TIMEOUT_S),
            keepalive_timeout=Duration.seconds(60),
        )
        api_behavior = cloudfront.BehaviorOptions(
            origin=alb_origin,
            allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
            cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
            origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        )
        distribution = cloudfront.Distribution(
            self,
            "UiDistribution",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(ui_bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                response_headers_policy=ui_headers,
            ),
            additional_behaviors={
                "/v1/*": api_behavior,
                "/metrics": api_behavior,
                "/health": api_behavior,
                "/debug/*": api_behavior,
            },
        )
        # Upload the UI, then clear CloudFront's copies so a redeploy is
        # served at once instead of after the edge cache expires (24 h).
        s3deploy.BucketDeployment(
            self,
            "DeployUi",
            sources=[s3deploy.Source.asset(os.path.join(SERVICES_ROOT, SERVICE_DIRS["Ui"]))],
            destination_bucket=ui_bucket,
            distribution=distribution,
            distribution_paths=["/*"],
        )

        # ------------------------------------------------------------------
        # Alarms: the SLOs, delivered to SNS (and email if alarm_email is set)
        # ------------------------------------------------------------------
        def alb_metric(alb, name, stat, label):
            return cw.Metric(
                namespace="AWS/ApplicationELB",
                metric_name=name,
                dimensions_map={"LoadBalancer": alb.load_balancer_full_name},
                statistic=stat,
                period=Duration.minutes(1),
                label=label,
            )

        def llm_metric(name, stat, label, pool=None):
            dims = {"Service": "gateway"}
            if pool:
                dims["Pool"] = pool
            return cw.Metric(
                namespace=METRIC_NAMESPACE,
                metric_name=name,
                dimensions_map=dims,
                statistic=stat,
                period=Duration.minutes(1),
                label=label,
            )

        pools = [primary] + ([fallback] if fallback else [])
        alarm_topic = sns.Topic(self, "AlarmTopic", display_name="LLM serving SLO alarms")
        if ctx("alarm_email"):
            alarm_topic.add_subscription(subs.EmailSubscription(ctx("alarm_email")))

        def slo_alarm(alarm_id: str, metric: cw.IMetric, threshold: float, description: str,
                      periods: int = 1, below: bool = False) -> cw.Alarm:
            alarm = cw.Alarm(
                self,
                alarm_id,
                metric=metric,
                threshold=threshold,
                evaluation_periods=periods,
                datapoints_to_alarm=periods,
                comparison_operator=(cw.ComparisonOperator.LESS_THAN_THRESHOLD if below
                                     else cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD),
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
                alarm_description=description,
            )
            alarm.add_alarm_action(cw_actions.SnsAction(alarm_topic))
            return alarm

        alarms = [
            slo_alarm("EdgeErrorsAlarm", alb_metric(public_alb, "HTTPCode_ELB_5XX_Count", "Sum", "ALB 5xx"), 1,
                      "The public ALB itself answered 5xx (502/503/504): no gateway, or one too slow."),
            slo_alarm("GatewayErrorsAlarm", alb_metric(public_alb, "HTTPCode_Target_5XX_Count", "Sum", "gateway 5xx"),
                      1, "The gateway answered 5xx. The only planned one is 503 when no inference "
                         "pool is reachable at all; anything else is a bug."),
            slo_alarm("SlowFirstTokenAlarm", llm_metric("TTFTms", "p95", "TTFT p95"), 15000,
                      "p95 time to first token above 15 s for 3 minutes.", periods=3),
            slo_alarm("TelemetryDlqAlarm", telemetry_dlq.metric_approximate_number_of_messages_visible(
                period=Duration.minutes(1)), 1, "Telemetry messages failed 3 times and were parked in the DLQ."),
        ]
        for pool in pools:
            alarms.append(slo_alarm(
                pool["name"].capitalize() + "PoolDownAlarm",
                pool["tg"].metrics.healthy_host_count(period=Duration.minutes(1), statistic="Minimum"),
                1, "No healthy llama-server in the {} pool for 2 minutes.".format(pool["name"]),
                periods=2, below=True,
            ))

        # ------------------------------------------------------------------
        # Dashboard
        # ------------------------------------------------------------------
        dashboard = cw.Dashboard(self, "Dashboard", dashboard_name="info7375-llm-serving")
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Slots busy per pool (primary instrument)",
                left=[llm_metric("SlotsBusy", "Maximum", p["name"] + " slots busy", pool=p["name"]) for p in pools],
                width=12,
            ),
            cw.GraphWidget(
                title="Waiting: in the gateway's queue vs inside llama-server (should stay 0)",
                left=[
                    llm_metric("GatewayQueued", "Maximum", "queued in gateway"),
                    llm_metric("RequestsQueued", "Maximum", "deferred inside llama-server"),
                ],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Time to first token and queue wait (ms)",
                left=[
                    llm_metric("TTFTms", "p50", "TTFT p50"),
                    llm_metric("TTFTms", "p95", "TTFT p95"),
                    llm_metric("QueueWaitMs", "p95", "queue wait p95"),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Answers and graceful refusals per minute",
                left=[
                    llm_metric("TotalMs", "SampleCount", "requests finished"),
                    llm_metric("AdmissionRejects", "Sum", "429 overloaded"),
                    llm_metric("RateLimitBlocks", "Sum", "429 rate limited"),
                    llm_metric("SafetyBlocks", "Sum", "safety blocks"),
                    llm_metric("CacheHits", "Sum", "cache hits"),
                ],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Failures and recoveries",
                left=[
                    llm_metric("Http5xx", "Sum", "gateway 5xx"),
                    llm_metric("UpstreamErrors", "Sum", "upstream errors"),
                    llm_metric("Failovers", "Sum", "failovers to another pool"),
                    alb_metric(public_alb, "HTTPCode_ELB_5XX_Count", "Sum", "public ALB 5xx"),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Output tokens/s per request, healthy servers per pool",
                left=[llm_metric("OutputTokensPerSecond", "Average", "tok/s per request")],
                right=[p["tg"].metrics.healthy_host_count(period=Duration.minutes(1), statistic="Minimum",
                                                          label=p["name"] + " healthy") for p in pools],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="ALB target response time p99 (s)",
                left=[
                    alb_metric(public_alb, "TargetResponseTime", "p99", "public ALB (gateway)"),
                    alb_metric(internal_alb, "TargetResponseTime", "p99", "internal ALB (inference)"),
                ],
                width=12,
            ),
            cw.AlarmStatusWidget(title="SLO alarms", alarms=alarms, width=12),
        )

        # ------------------------------------------------------------------
        # Outputs
        # ------------------------------------------------------------------
        CfnOutput(self, "UiUrl", value=f"https://{distribution.distribution_domain_name}")
        CfnOutput(self, "PublicAlbDns", value=public_alb.load_balancer_dns_name)
        CfnOutput(self, "ArtilleryTarget", value="http://" + public_alb.load_balancer_dns_name)
        CfnOutput(self, "CapacityUrl", value="http://{}/v1/capacity".format(public_alb.load_balancer_dns_name))
        CfnOutput(self, "MetricsUrl", value="http://{}/metrics".format(public_alb.load_balancer_dns_name))
        CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        CfnOutput(self, "GatewayServiceName", value=gw_service.service_name)
        CfnOutput(self, "InferenceServiceName", value=primary["service"].service_name)
        if fallback:
            CfnOutput(self, "FallbackServiceName", value=fallback["service"].service_name)
        CfnOutput(self, "AlarmTopicArn", value=alarm_topic.topic_arn)
        CfnOutput(
            self,
            "DashboardUrl",
            value="https://{}.console.aws.amazon.com/cloudwatch/home?region={}#dashboards:name=info7375-llm-serving".format(
                self.region, self.region
            ),
        )
