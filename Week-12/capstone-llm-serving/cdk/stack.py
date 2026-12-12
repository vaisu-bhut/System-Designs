"""INFO7375 capstone: LLM serving stack ("Design Claude" core + GPU + Extensions).

Architecture:
  Client / Artillery -> CloudFront (S3 UI + /v1/* -> Public ALB :80)
                     -> Gateway (FastAPI, Fargate, AutoScaling)
                     -> Internal ALB :8080 (Least Outstanding Requests)
                     -> Inference (llama-server, ECS GPU EC2 or Fargate CPU)
  State & Async:
                     -> DynamoDB (Sessions, User Memory, Usage Totals)
                     -> SQS -> Lambda (Async Telemetry & Safety Audit)

Every value marked SPEC: is a design decision. Override any of them at deploy
time without editing this file, for example:
  cdk deploy -c use_gpu=false -c inference_slots=4
"""
import os

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_autoscaling as autoscaling,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cloudwatch as cw,
    aws_dynamodb as dynamodb,
    aws_ec2 as ec2,
    aws_ecr_assets as ecr_assets,
    aws_ecs as ecs,
    aws_elasticloadbalancingv2 as elbv2,
    aws_iam as iam,
    aws_lambda as _lambda,
    aws_lambda_event_sources as lambda_events,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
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

# SPEC defaults. Each one can be overridden with -c name=value.
DEFAULTS = {
    # Compute mode
    "use_gpu": "true",                # SPEC: true (ECS GPU EC2) | false (Fargate CPU)
    "gpu_instance_type": "g4dn.xlarge",  # SPEC: T4 GPU (~$0.53/hr)
    # Inference tier sizing
    "inference_cpu": "4096",          # SPEC: vCPU units (4096 = 4 vCPU)
    "inference_memory": "8192",       # SPEC: MiB. Model + KV cache must fit.
    "inference_count": "1",           # SPEC: number of inference tasks
    "inference_slots": "8",           # SPEC: llama-server --parallel (decode slots)
    "inference_ctx": "16384",         # SPEC: total --ctx-size, SPLIT across slots
    "inference_threads": "4",         # SPEC: --threads, usually = vCPU count
    # Gateway tier sizing and behavior
    "gateway_cpu": "512",             # SPEC
    "gateway_memory": "1024",         # SPEC
    "gateway_count": "1",             # SPEC
    "inference_read_timeout_s": "60", # SPEC: max silence between upstream chunks
    "safety_mode": "input_output",    # SPEC: off | input | input_output
    "enable_thinking": "false",       # SPEC: Qwen3.5 thinking mode
    "rate_limit_tpm": "24000",        # SPEC: tokens per minute per user
    "rate_limit_burst": "6000",       # SPEC: burst token capacity
    "max_tokens_cap": "1024",         # SPEC: max output tokens per request
    # Network / lifecycle
    "alb_idle_timeout_s": "60",       # SPEC: applies to BOTH ALBs
    "health_grace_s": "240",          # SPEC: seconds before ECS trusts health checks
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
        model_bucket_name = self.node.try_get_context("model_bucket")
        model_key = self.node.try_get_context("model_key")
        if not model_bucket_name or model_bucket_name.startswith("REPLACE"):
            raise ValueError(
                "Set model_bucket in cdk.json or pass -c model_bucket=NAME. "
                "See RUNBOOK.md step 2."
            )

        # ------------------------------------------------------------------
        # Network
        # ------------------------------------------------------------------
        vpc = ec2.Vpc(self, "Vpc", max_azs=2, nat_gateways=1)
        cluster = ecs.Cluster(self, "Cluster", vpc=vpc, container_insights=True)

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

        idle_timeout = Duration.seconds(ctx_int("alb_idle_timeout_s"))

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

        telemetry_queue = sqs.Queue(
            self,
            "TelemetryQueue",
            retention_period=Duration.days(1),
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
        telemetry_fn.add_event_source(lambda_events.SqsEventSource(telemetry_queue, batch_size=10))

        # ------------------------------------------------------------------
        # Inference tier: ModelFetcher (init) + llama-server (GPU EC2 or CPU Fargate)
        # ------------------------------------------------------------------
        model_bucket = s3.Bucket.from_bucket_name(self, "ModelBucket", model_bucket_name)
        inf_logs = log_group("Inference")
        inf_sg = ec2.SecurityGroup(
            self, "InferenceSg", vpc=vpc, description="Inference tasks", allow_all_outbound=True
        )

        if use_gpu:
            gpu_role = iam.Role(
                self,
                "GpuInstanceRole",
                assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
                managed_policies=[
                    iam.ManagedPolicy.from_aws_managed_policy_name(
                        "service-role/AmazonEC2ContainerServiceforEC2Role"
                    ),
                    iam.ManagedPolicy.from_aws_managed_policy_name(
                        "AmazonSSMManagedInstanceCore"
                    ),
                ],
            )
            gpu_lt = ec2.LaunchTemplate(
                self,
                "GpuLaunchTemplate",
                instance_type=ec2.InstanceType(ctx("gpu_instance_type")),
                machine_image=ecs.EcsOptimizedImage.amazon_linux2(ecs.AmiHardwareType.GPU),
                role=gpu_role,
                security_group=inf_sg,
                user_data=ec2.UserData.for_linux(),
            )
            gpu_asg = autoscaling.AutoScalingGroup(
                self,
                "GpuAsg",
                vpc=vpc,
                launch_template=gpu_lt,
                min_capacity=1,
                max_capacity=2,
                desired_capacity=ctx_int("inference_count"),
            )
            gpu_cp = ecs.AsgCapacityProvider(self, "GpuCapacityProvider", auto_scaling_group=gpu_asg)
            cluster.add_asg_capacity_provider(gpu_cp)

            inf_task = ecs.Ec2TaskDefinition(
                self,
                "InferenceTask",
                network_mode=ecs.NetworkMode.AWS_VPC,
            )
            inf_build_args = {"BASE_IMAGE": "ghcr.io/ggml-org/llama.cpp:server-cuda"}
            gpu_layers = "99"
            gpu_count = 1
        else:
            inf_task = ecs.FargateTaskDefinition(
                self,
                "InferenceTask",
                cpu=ctx_int("inference_cpu"),
                memory_limit_mib=ctx_int("inference_memory"),
                runtime_platform=x86,
            )
            inf_build_args = {}
            gpu_layers = "0"
            gpu_count = None

        inf_task.add_volume(name="models")
        model_bucket.grant_read(inf_task.task_role)

        fetcher = inf_task.add_container(
            "ModelFetcher",
            image=image_for("ModelFetcher"),
            essential=False,
            memory_limit_mib=1024 if use_gpu else None,
            environment={
                "MODEL_BUCKET": model_bucket_name,
                "MODEL_KEY": model_key,
                "MODEL_PATH": "/models/model.gguf",
            },
            logging=ecs.LogDrivers.aws_logs(stream_prefix="fetcher", log_group=inf_logs),
        )
        fetcher.add_mount_points(
            ecs.MountPoint(container_path="/models", source_volume="models", read_only=False)
        )

        server = inf_task.add_container(
            "Inference",
            image=image_for("Inference", build_args=inf_build_args),
            essential=True,
            memory_limit_mib=12288 if use_gpu else None,
            gpu_count=gpu_count,
            environment={
                "MODEL_PATH": "/models/model.gguf",
                "LLAMA_PARALLEL": ctx("inference_slots"),
                "LLAMA_CTX": ctx("inference_ctx"),
                "LLAMA_THREADS": ctx("inference_threads"),
                "LLAMA_PORT": "8080",
                "LLAMA_GPU_LAYERS": gpu_layers,
            },
            port_mappings=[ecs.PortMapping(container_port=8080)],
            logging=ecs.LogDrivers.aws_logs(stream_prefix="inference", log_group=inf_logs),
        )
        server.add_mount_points(
            ecs.MountPoint(container_path="/models", source_volume="models", read_only=True)
        )
        server.add_container_dependencies(
            ecs.ContainerDependency(
                container=fetcher,
                condition=ecs.ContainerDependencyCondition.SUCCESS,
            )
        )

        if use_gpu:
            inf_service = ecs.Ec2Service(
                self,
                "InferenceService",
                cluster=cluster,
                task_definition=inf_task,
                desired_count=ctx_int("inference_count"),
                security_groups=[inf_sg],
                enable_execute_command=True,
                health_check_grace_period=Duration.seconds(ctx_int("health_grace_s")),
                capacity_provider_strategies=[
                    ecs.CapacityProviderStrategy(capacity_provider=gpu_cp.capacity_provider_name, weight=1)
                ],
            )
        else:
            inf_service = ecs.FargateService(
                self,
                "InferenceService",
                cluster=cluster,
                task_definition=inf_task,
                desired_count=ctx_int("inference_count"),
                security_groups=[inf_sg],
                enable_execute_command=True,
                health_check_grace_period=Duration.seconds(ctx_int("health_grace_s")),
            )

        internal_alb = elbv2.ApplicationLoadBalancer(
            self,
            "InternalAlb",
            vpc=vpc,
            internet_facing=False,
            idle_timeout=idle_timeout,
        )
        inf_listener = internal_alb.add_listener(
            "InferenceListener",
            port=8080,
            protocol=elbv2.ApplicationProtocol.HTTP,
            open=False,
        )
        inf_tg = inf_listener.add_targets(
            "InferenceTargets",
            port=8080,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[
                inf_service.load_balancer_target(
                    container_name="Inference", container_port=8080
                )
            ],
            health_check=elbv2.HealthCheck(
                path="/health",
                interval=Duration.seconds(15),
                timeout=Duration.seconds(5),
                healthy_threshold_count=2,
                unhealthy_threshold_count=3,
            ),
            deregistration_delay=Duration.seconds(30),
        )
        inf_tg.set_attribute("load_balancing.algorithm.type", "least_outstanding_requests")

        # ------------------------------------------------------------------
        # Gateway tier (with Auto-Scaling + DynamoDB/SQS permissions)
        # ------------------------------------------------------------------
        total_slots = ctx_int("inference_slots") * ctx_int("inference_count")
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
            environment={
                "INFERENCE_URL": "http://{}:8080".format(internal_alb.load_balancer_dns_name),
                "INFERENCE_READ_TIMEOUT_S": ctx("inference_read_timeout_s"),
                "SAFETY_MODE": ctx("safety_mode"),
                "ENABLE_THINKING": ctx("enable_thinking"),
                "METRIC_NAMESPACE": METRIC_NAMESPACE,
                "EXPOSE_DEBUG": "true",
                "MAX_CONCURRENT_SLOTS": str(total_slots),
                "MAX_QUEUE_DEPTH": str(total_slots),
                "RATE_LIMIT_TPM": ctx("rate_limit_tpm"),
                "RATE_LIMIT_BURST": ctx("rate_limit_burst"),
                "MAX_TOKENS_CAP": ctx("max_tokens_cap"),
                "CONVERSATIONS_TABLE": conversations_table.table_name,
                "TELEMETRY_QUEUE_URL": telemetry_queue.queue_url,
            },
            port_mappings=[ecs.PortMapping(container_port=8000)],
            logging=ecs.LogDrivers.aws_logs(stream_prefix="gateway", log_group=log_group("Gateway")),
        )
        gw_sg = ec2.SecurityGroup(
            self, "GatewaySg", vpc=vpc, description="Gateway tasks", allow_all_outbound=True
        )
        gw_service = ecs.FargateService(
            self,
            "GatewayService",
            cluster=cluster,
            task_definition=gw_task,
            desired_count=ctx_int("gateway_count"),
            security_groups=[gw_sg],
            enable_execute_command=True,
            health_check_grace_period=Duration.seconds(60),
        )
        gw_scaling = gw_service.auto_scale_task_count(min_capacity=1, max_capacity=4)
        gw_scaling.scale_on_cpu_utilization(
            "GatewayCpuScaling",
            target_utilization_percent=60,
            scale_in_cooldown=Duration.seconds(60),
            scale_out_cooldown=Duration.seconds(30),
        )

        internal_alb.connections.allow_from(
            gw_sg, ec2.Port.tcp(8080), "Gateway to internal ALB"
        )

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
        public_listener.add_targets(
            "GatewayTargets",
            port=8000,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[gw_service.load_balancer_target(container_name="Gateway", container_port=8000)],
            health_check=elbv2.HealthCheck(path="/health", interval=Duration.seconds(15)),
            deregistration_delay=Duration.seconds(30),
        )

        # ------------------------------------------------------------------
        # Edge UI (Week 7: S3 + CloudFront routing API calls to Public ALB)
        # ------------------------------------------------------------------
        ui_bucket = s3.Bucket(
            self,
            "UiBucket",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        s3deploy.BucketDeployment(
            self,
            "DeployUi",
            sources=[s3deploy.Source.asset(os.path.join(SERVICES_ROOT, SERVICE_DIRS["Ui"]))],
            destination_bucket=ui_bucket,
        )

        alb_origin = origins.HttpOrigin(
            public_alb.load_balancer_dns_name,
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTP_ONLY,
        )
        api_behavior = cloudfront.BehaviorOptions(
            origin=alb_origin,
            allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
            cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
            origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.ALLOW_ALL,
        )
        distribution = cloudfront.Distribution(
            self,
            "UiDistribution",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(ui_bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            ),
            additional_behaviors={
                "/v1/*": api_behavior,
                "/metrics": api_behavior,
                "/health": api_behavior,
                "/debug/*": api_behavior,
            },
        )

        # ------------------------------------------------------------------
        # Dashboard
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

        def llm_metric(name, stat, label):
            return cw.Metric(
                namespace=METRIC_NAMESPACE,
                metric_name=name,
                dimensions_map={"Service": "gateway"},
                statistic=stat,
                period=Duration.minutes(1),
                label=label,
            )

        dashboard = cw.Dashboard(self, "Dashboard", dashboard_name="info7375-llm-serving")
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Slots: busy vs queued (primary instrument)",
                left=[
                    llm_metric("SlotsBusy", "Maximum", "slots busy"),
                    llm_metric("RequestsQueued", "Maximum", "requests queued in llama-server"),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Time to first token (ms)",
                left=[
                    llm_metric("TTFTms", "p50", "TTFT p50"),
                    llm_metric("TTFTms", "p99", "TTFT p99"),
                ],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cw.GraphWidget(
                title="Output tokens/s per request (avg) and inference CPU",
                left=[llm_metric("OutputTokensPerSecond", "Average", "tok/s per request")],
                right=[inf_service.metric_cpu_utilization(period=Duration.minutes(1))],
                width=12,
            ),
            cw.GraphWidget(
                title="Rejections, cache hits, and errors",
                left=[
                    llm_metric("SafetyBlocks", "Sum", "safety blocks"),
                    llm_metric("RateLimitBlocks", "Sum", "rate limit 429s"),
                    llm_metric("CacheHits", "Sum", "cache hits"),
                    llm_metric("UpstreamErrors", "Sum", "upstream errors"),
                    alb_metric(public_alb, "HTTPCode_ELB_504_Count", "Sum", "public ALB 504"),
                    alb_metric(public_alb, "HTTPCode_ELB_502_Count", "Sum", "public ALB 502"),
                ],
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
                width=24,
            ),
        )

        # ------------------------------------------------------------------
        # Outputs
        # ------------------------------------------------------------------
        CfnOutput(self, "UiUrl", value=f"https://{distribution.distribution_domain_name}")
        CfnOutput(self, "PublicAlbDns", value=public_alb.load_balancer_dns_name)
        CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        CfnOutput(self, "GatewayServiceName", value=gw_service.service_name)
        CfnOutput(self, "InferenceServiceName", value=inf_service.service_name)
        CfnOutput(
            self,
            "DashboardUrl",
            value="https://{}.console.aws.amazon.com/cloudwatch/home?region={}#dashboards:name=info7375-llm-serving".format(
                self.region, self.region
            ),
        )
