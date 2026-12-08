"""
INFO7375 Week 11 - Distributed Consensus (SAGA Pattern)

Same base topology as Week 6 (Aurora + DynamoDB + 4 Fargate services
behind a public ALB for OrderService and an internal ALB for the
downstream services), plus an SNS topic + SQS queue for the outbox
pattern's published events.

Service directory name mapping is an explicit dict, not string
manipulation (PaymentService -> payment_service, not paymentservice) -
this bit us in Week 4's CDK synth and is a standing rule for every
week since.
"""

import os

from aws_cdk import (
    Stack,
    Duration,
    RemovalPolicy,
    CfnOutput,
    aws_ec2 as ec2,
    aws_ecs as ecs,
    aws_ecs_patterns as ecs_patterns,
    aws_elasticloadbalancingv2 as elbv2,
    aws_elasticloadbalancingv2_targets as elbv2_targets,
    aws_rds as rds,
    aws_dynamodb as dynamodb,
    aws_sns as sns,
    aws_sns_subscriptions as sns_subs,
    aws_sqs as sqs,
    aws_iam as iam,
    aws_cloudwatch as cloudwatch,
    aws_logs as logs,
)
from constructs import Construct

SERVICES_DIR = os.path.join(os.path.dirname(__file__), "..", "services")

# Explicit mapping, not string manipulation - PaymentService synths to
# a directory named payment_service (underscore), not paymentservice.
SERVICE_DIR_MAP = {
    "InventoryService": "inventory_service",
    "PaymentService": "payment_service",
    "ShippingService": "shipping_service",
}

INTERNAL_PORTS = {
    "PaymentService": 8001,
    "ShippingService": 8002,
    "InventoryService": 8003,
}


class Week11DistributedConsensusStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # -------------------------------------------------------------
        # Networking
        # -------------------------------------------------------------
        vpc = ec2.Vpc(
            self,
            "Week11Vpc",
            max_azs=2,
            nat_gateways=1,
            subnet_configuration=[
                ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24),
                ec2.SubnetConfiguration(
                    name="private", subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS, cidr_mask=24
                ),
                ec2.SubnetConfiguration(
                    name="isolated", subnet_type=ec2.SubnetType.PRIVATE_ISOLATED, cidr_mask=24
                ),
            ],
        )

        cluster = ecs.Cluster(self, "Week11Cluster", vpc=vpc, container_insights=True)

        # -------------------------------------------------------------
        # Aurora PostgreSQL - OrderService's store (orders, saga_state,
        # outbox_events tables, all created by SQLAlchemy on startup).
        # SPEC: writer-only this week, no reader replica - Week 11's
        # lesson is compensating transactions, not replica lag (that
        # was Week 6 Scenario C). Add a reader back if a future
        # iteration of this week wants to combine the two lessons.
        # -------------------------------------------------------------
        db_security_group = ec2.SecurityGroup(
            self, "DbSecurityGroup", vpc=vpc, description="Aurora access for OrderService", allow_all_outbound=False
        )

        aurora_cluster = rds.DatabaseCluster(
            self,
            "OrdersAurora",
            #~dk
            #engine=rds.DatabaseClusterEngine.aurora_postgres(version=rds.AuroraPostgresEngineVersion.VER_15_4),
            engine=rds.DatabaseClusterEngine.aurora_postgres(
                    version=rds.AuroraPostgresEngineVersion.of(
                        aurora_postgres_full_version="15.18",
                        aurora_postgres_major_version="15",
                    )
            ),
            writer=rds.ClusterInstance.provisioned("Writer", instance_type=ec2.InstanceType.of(
                ec2.InstanceClass.BURSTABLE3, ec2.InstanceSize.MEDIUM
            )),
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED),
            security_groups=[db_security_group],
            default_database_name="orders",
            removal_policy=RemovalPolicy.DESTROY,
        )

        # -------------------------------------------------------------
        # DynamoDB - InventoryService's store, unchanged ownership
        # model from Week 6, plus the new idempotency dedup table.
        # -------------------------------------------------------------
        inventory_table = dynamodb.Table(
            self,
            "InventoryTable",
            partition_key=dynamodb.Attribute(name="id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
        )

        idempotency_table = dynamodb.Table(
            self,
            "InventoryIdempotencyTable",
            partition_key=dynamodb.Attribute(name="idempotency_key", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            removal_policy=RemovalPolicy.DESTROY,
        )

        # -------------------------------------------------------------
        # SNS + SQS - the outbox pattern's publish target. OrderService
        # writes outbox rows in the same Aurora transaction as the
        # order status change, then a background poller publishes
        # unpublished rows here. The SQS subscription exists so
        # students can verify events actually got published (poll the
        # queue) without needing a Week-5-style consumer Lambda.
        # -------------------------------------------------------------
        order_events_topic = sns.Topic(self, "OrderEventsTopic", topic_name="week11-order-events")
        order_events_queue = sqs.Queue(
            self,
            "OrderEventsVerificationQueue",
            retention_period=Duration.hours(4),
            removal_policy=RemovalPolicy.DESTROY,
        )
        order_events_topic.add_subscription(sns_subs.SqsSubscription(order_events_queue))

        # -------------------------------------------------------------
        # Internal ALB for PaymentService, ShippingService,
        # InventoryService. Same pattern as Week 4/6: explicit
        # protocol=HTTP on non-standard ports, because AWS cannot infer
        # protocol from the port number alone.
        # -------------------------------------------------------------
        internal_alb_sg = ec2.SecurityGroup(
            self, "InternalAlbSg", vpc=vpc, description="Internal ALB for downstream services"
        )
        internal_alb = elbv2.ApplicationLoadBalancer(
            self, "InternalAlb", vpc=vpc, internet_facing=False, security_group=internal_alb_sg
        )

        internal_services = {}
        for name, dir_name in SERVICE_DIR_MAP.items():
            port = INTERNAL_PORTS[name]

            task_def = ecs.FargateTaskDefinition(self, "{}TaskDef".format(name), cpu=256, memory_limit_mib=512)

            env = {}
            if name == "InventoryService":
                env["USE_DYNAMODB"] = "true"
                env["INVENTORY_TABLE"] = inventory_table.table_name
                env["IDEMPOTENCY_TABLE"] = idempotency_table.table_name

            container = task_def.add_container(
                "{}Container".format(name),
                image=ecs.ContainerImage.from_asset(os.path.join(SERVICES_DIR, dir_name)),
                environment=env,
                logging=ecs.LogDrivers.aws_logs(stream_prefix=name, log_retention=logs.RetentionDays.THREE_DAYS),
            )
            container.add_port_mappings(ecs.PortMapping(container_port=port))

            if name == "InventoryService":
                inventory_table.grant_read_write_data(task_def.task_role)
                idempotency_table.grant_read_write_data(task_def.task_role)

            service_sg = ec2.SecurityGroup(
                self, "{}Sg".format(name), vpc=vpc, description="{} service security group".format(name)
            )
            service_sg.add_ingress_rule(internal_alb_sg, ec2.Port.tcp(port), "Internal ALB to {}".format(name))

            fargate_service = ecs.FargateService(
                self,
                "{}Service".format(name),
                cluster=cluster,
                task_definition=task_def,
                desired_count=2,
                security_groups=[service_sg],
                vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
                enable_execute_command=True,
            )

            target_group = elbv2.ApplicationTargetGroup(
                self,
                "{}Tg".format(name),
                vpc=vpc,
                port=port,
                protocol=elbv2.ApplicationProtocol.HTTP,
                targets=[fargate_service],
                health_check=elbv2.HealthCheck(path="/health", interval=Duration.seconds(15), timeout=Duration.seconds(5)),
            )
            internal_alb.add_listener(
                "{}Listener".format(name),
                port=port,
                protocol=elbv2.ApplicationProtocol.HTTP,  # explicit - required for non-standard ports
                default_target_groups=[target_group],
            )

            internal_services[name] = fargate_service

        # -------------------------------------------------------------
        # OrderService - public ALB, the SAGA orchestrator.
        # -------------------------------------------------------------
        order_task_def = ecs.FargateTaskDefinition(self, "OrderServiceTaskDef", cpu=512, memory_limit_mib=1024)
        order_container = order_task_def.add_container(
            "OrderServiceContainer",
            image=ecs.ContainerImage.from_asset(os.path.join(SERVICES_DIR, "order_service")),
            environment={
                "DB_HOST": aurora_cluster.cluster_endpoint.hostname,
                "DB_PORT": "5432",
                "DB_NAME": "orders",
                "INVENTORY_URL": "http://{}:{}".format(internal_alb.load_balancer_dns_name, INTERNAL_PORTS["InventoryService"]),
                "PAYMENT_URL": "http://{}:{}".format(internal_alb.load_balancer_dns_name, INTERNAL_PORTS["PaymentService"]),
                "SHIPPING_URL": "http://{}:{}".format(internal_alb.load_balancer_dns_name, INTERNAL_PORTS["ShippingService"]),
                "SNS_TOPIC_ARN": order_events_topic.topic_arn,
                "RECOVERY_INTERVAL_S": "15",
                "RECOVERY_STALE_S": "20",
            },
            secrets={
                "DB_USER": ecs.Secret.from_secrets_manager(aurora_cluster.secret, "username"),
                "DB_PASS": ecs.Secret.from_secrets_manager(aurora_cluster.secret, "password"),
            },
            logging=ecs.LogDrivers.aws_logs(stream_prefix="OrderService", log_retention=logs.RetentionDays.THREE_DAYS),
        )
        order_container.add_port_mappings(ecs.PortMapping(container_port=8000))
        order_events_topic.grant_publish(order_task_def.task_role)

        order_service_sg = ec2.SecurityGroup(self, "OrderServiceSg", vpc=vpc, description="OrderService security group")
        db_security_group.add_ingress_rule(order_service_sg, ec2.Port.tcp(5432), "OrderService to Aurora")

        public_alb_sg = ec2.SecurityGroup(self, "PublicAlbSg", vpc=vpc, description="Public ALB for OrderService")
        order_service_sg.add_ingress_rule(public_alb_sg, ec2.Port.tcp(8000), "Public ALB to OrderService")
        internal_alb_sg.add_ingress_rule(order_service_sg, ec2.Port.tcp_range(8001, 8003), "OrderService to internal ALB")

        order_fargate_service = ecs.FargateService(
            self,
            "OrderServiceService",
            cluster=cluster,
            task_definition=order_task_def,
            desired_count=1,
            # SPEC: desired_count=1 on purpose. Scenario D injects a
            # process crash - with desired_count>1, ECS could route
            # around the dying task before students observe the
            # recovery loop actually doing the work, muddying the
            # before/after story. A single task makes "it died, ECS
            # replaced it, the replacement recovered the saga" the only
            # explanation available.
            security_groups=[order_service_sg],
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            enable_execute_command=True,
        )

        public_alb = elbv2.ApplicationLoadBalancer(
            self, "PublicAlb", vpc=vpc, internet_facing=True, security_group=public_alb_sg
        )
        public_target_group = elbv2.ApplicationTargetGroup(
            self,
            "OrderServiceTg",
            vpc=vpc,
            port=8000,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[order_fargate_service],
            health_check=elbv2.HealthCheck(path="/health", interval=Duration.seconds(15), timeout=Duration.seconds(5)),
        )
        public_alb.add_listener(
            "OrderServiceListener", port=80, protocol=elbv2.ApplicationProtocol.HTTP, default_target_groups=[public_target_group]
        )

        # -------------------------------------------------------------
        # CloudWatch dashboard. This week's primary instrument is NOT
        # a single metric the way Week 6's replica lag or Week 7's
        # cache hit rate were - it's saga OUTCOME distribution
        # (COMPLETED vs COMPENSATED vs COMPENSATION_FAILED), which
        # lives in application logs, not a CloudWatch metric namespace.
        # The dashboard below gives the infrastructure-level view;
        # RUNBOOK.md tells students to pair it with `/admin/state` and
        # the saga log lines for the outcome-level view.
        # -------------------------------------------------------------
        dashboard = cloudwatch.Dashboard(self, "Week11Dashboard", dashboard_name="Week11-Distributed-Consensus")
        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title="OrderService ALB Target Response Time",
                left=[public_target_group.metrics.target_response_time()],
                width=12,
            ),
            cloudwatch.GraphWidget(
                title="OrderService ALB 5xx",
                left=[public_target_group.metrics.http_code_target(elbv2.HttpCodeTarget.TARGET_5XX_COUNT)],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title="SNS OrderEventsTopic - Messages Published",
                left=[order_events_topic.metric_number_of_messages_published()],
                width=12,
            ),
            cloudwatch.GraphWidget(
                title="SQS Verification Queue Depth",
                left=[order_events_queue.metric_approximate_number_of_messages_visible()],
                width=12,
            ),
        )

        # -------------------------------------------------------------
        # Outputs
        # -------------------------------------------------------------
        CfnOutput(self, "PublicAlbDnsName", value=public_alb.load_balancer_dns_name)
        CfnOutput(self, "InternalAlbDnsName", value=internal_alb.load_balancer_dns_name)
        CfnOutput(self, "AuroraEndpoint", value=aurora_cluster.cluster_endpoint.hostname)
        CfnOutput(self, "AuroraSecretArn", value=aurora_cluster.secret.secret_arn)
        CfnOutput(self, "InventoryTableName", value=inventory_table.table_name)
        CfnOutput(self, "IdempotencyTableName", value=idempotency_table.table_name)
        CfnOutput(self, "OrderEventsTopicArn", value=order_events_topic.topic_arn)
        CfnOutput(self, "OrderEventsQueueUrl", value=order_events_queue.queue_url)
        CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        CfnOutput(
            self,
            "DashboardUrl",
            value="https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1#dashboards:name=Week11-Distributed-Consensus",
        )
