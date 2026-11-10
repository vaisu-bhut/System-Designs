"""
INFO7375 Week 6 - Data Storage Patterns CDK Stack

Topology:
  Internet
      |
  Public ALB (HTTP :80)
      |
  OrderService (ECS Fargate :8000)
      |-- Aurora PostgreSQL (orders, users, order_items)
      |-- ElastiCache Redis (shared product catalog cache)
      |-- calls InventoryService POST /decrement
      |-- calls PaymentService POST /charge
      |-- calls ShippingService POST /quote

  InventoryService (ECS Fargate :8003) - NEW this week
      |-- DynamoDB (products, stock counts)
      |-- atomic conditional decrements
      |-- GET /products, GET /products/:id
      |-- POST /decrement

  PaymentService (ECS Fargate :8001) - unchanged from Week 4
  ShippingService (ECS Fargate :8002) - unchanged from Week 4

  Shared infrastructure:
      |-- ElastiCache Redis (cache.t3.micro, single node)
      |-- Aurora PostgreSQL cluster (db.t3.medium + 1 read replica)
      |-- DynamoDB table (on-demand billing)

KEY DIFFERENCES FROM WEEK 4:
  - Database is SPLIT: OrderService owns Aurora, InventoryService owns DynamoDB
  - Shared cache: ElastiCache Redis replaces in-process LRU cache
  - New InventoryService: owns all product and stock data
  - OrderService no longer reads products table directly
  - Cross-service consistency is now EVENTUAL, not transactional

WHAT THIS ENABLES (and what it breaks):
  - Cache survives OrderService restarts (fixes Week 3 Scenario B)
  - Stock decrements are atomic per-product (DynamoDB conditional writes)
  - BUT: creating an order and decrementing stock are no longer one transaction
  - Brief windows of inconsistency are now possible and observable

"""
import aws_cdk as cdk
from aws_cdk import (
    aws_ec2 as ec2,
    aws_ecs as ecs,
    aws_rds as rds,
    aws_dynamodb as dynamodb,
    aws_elasticache as elasticache,
    aws_elasticloadbalancingv2 as elbv2,
    aws_iam as iam,
    aws_cloudwatch as cw,
    aws_cloudwatch_actions as cw_actions,
    aws_sns as sns,
    aws_logs as logs,
    aws_servicediscovery as sd,
)
#from aws_cdk import aws_ssm as ssm
from constructs import Construct

import boto3
import sys

# -- Synth-time Redis endpoint resolution ----------------------------------
# Resolves the ElastiCache endpoint by calling AWS at cdk synth time.
# Requires boto3 and valid AWS credentials during synth.
# Falls back to empty string with a warning if lookup fails
# (e.g. on first deploy before the cluster exists).
#
# TO REVERT to manual 2-step deploy:
#   1. Remove this block
#   2. In OrderService environment, replace "REDIS_HOST": _redis_host
#      with "REDIS_HOST": "REPLACE_AFTER_DEPLOY"
#   3. After cdk deploy, get endpoint from stack outputs and hotswap
try:
    _ec = boto3.client("elasticache", region_name="us-east-1")
    _clusters = _ec.describe_cache_clusters(
        CacheClusterId="week6-redis",
        ShowCacheNodeInfo=True,
    )
    _redis_host = _clusters["CacheClusters"][0]["CacheNodes"][0]["Endpoint"]["Address"]
    print(f"[stack.py] Redis endpoint resolved at synth time: {_redis_host}", file=sys.stderr)
except Exception as _e:
    print(f"[stack.py] WARNING: could not resolve Redis endpoint at synth time: {_e}", file=sys.stderr)
    print("[stack.py] REDIS_HOST will be empty - Redis will show degraded on /health", file=sys.stderr)
    print("[stack.py] After first deploy: get endpoint from stack outputs and cdk deploy --hotswap", file=sys.stderr)
    _redis_host = ""
# --------------------------------------------------------------------------


class DataStorageStack(cdk.Stack):
    def __init__(self, scope: Construct, id: str, **kwargs):
        super().__init__(scope, id, **kwargs)

        # -- VPC ------------------------------------------------------------
        vpc = ec2.Vpc(
            self, "DataStorageVpc",
            max_azs=2,
            nat_gateways=1,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="Public",
                    subnet_type=ec2.SubnetType.PUBLIC,
                    cidr_mask=24,
                ),
                ec2.SubnetConfiguration(
                    name="Private",
                    subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS,
                    cidr_mask=24,
                ),
                ec2.SubnetConfiguration(
                    name="Isolated",
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED,
                    cidr_mask=24,
                ),
            ],
        )

        # -- Cloud Map namespace ---------------------------------------------
        namespace = sd.PrivateDnsNamespace(
            self, "ServiceNamespace",
            name="info7375.local",
            vpc=vpc,
            description="Week 6 internal service discovery",
        )

        # -- Security groups -------------------------------------------------
        aurora_sg = ec2.SecurityGroup(
            self, "AuroraSg", vpc=vpc,
            description="Aurora: accept Postgres from ECS services",
            allow_all_outbound=False,
        )

        redis_sg = ec2.SecurityGroup(
            self, "RedisSg", vpc=vpc,
            description="Redis: accept from ECS services",
            allow_all_outbound=False,
        )

        # -- Aurora PostgreSQL cluster ---------------------------------------
        # Replaces plain RDS from Weeks 3 and 4.
        # One writer instance + one reader instance.
        # OrderService writes to the writer endpoint.
        # Read-heavy product catalog queries can use the reader endpoint.
        aurora_secret = rds.DatabaseSecret(
            self, "AuroraSecret", username="appuser"
        )

        # Need to find versions available, first:
        # aws rds describe-db-engine-versions \
        #    --engine aurora-postgresql \
        #    --query 'DBEngineVersions[*].EngineVersion' \
        #    --output table 
        # Also:
        #python3 -c "from aws_cdk import aws_rds as rds; versions = [
        #v for v in dir(rds.AuroraPostgresEngineVersion) if v.startswith('VER_14')
        #]; print(versions)"
        # then, replace VER_15_13 below..
        aurora_cluster = rds.DatabaseCluster(
            self, "AuroraCluster",
            engine=rds.DatabaseClusterEngine.aurora_postgres(
                version=rds.AuroraPostgresEngineVersion.VER_14_6
            ),
            credentials=rds.Credentials.from_secret(aurora_secret),
            default_database_name="orderdb",
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_ISOLATED
            ),
            security_groups=[aurora_sg],
            # Writer instance
            writer=rds.ClusterInstance.provisioned(
                "Writer",
                instance_type=ec2.InstanceType.of(
                    ec2.InstanceClass.T3, ec2.InstanceSize.MEDIUM
                ),
                publicly_accessible=False,
            ),
            # Reader instance - used for Scenario C (replica lag)
            readers=[
                rds.ClusterInstance.provisioned(
                    "Reader",
                    instance_type=ec2.InstanceType.of(
                        ec2.InstanceClass.T3, ec2.InstanceSize.MEDIUM
                    ),
                    publicly_accessible=False,
                ),
            ],
            removal_policy=cdk.RemovalPolicy.DESTROY,
            deletion_protection=False,
            # Aurora clusters require a minimum backup retention of 1 day, I can't
            # set it to 0 like we did for plain RDS
            backup=rds.BackupProps(retention=cdk.Duration.days(1)),
            storage_encrypted=True,
        )

        # -- DynamoDB - inventory --------------------------------------------
        # Owned exclusively by InventoryService.
        # OrderService NEVER reads or writes this table directly.
        # All product/stock data goes through InventoryService's API.
        inventory_table = dynamodb.Table(
            self, "InventoryTable",
            table_name="week6-inventory",
            partition_key=dynamodb.Attribute(
                name="product_id",
                type=dynamodb.AttributeType.STRING,
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
            point_in_time_recovery=False,
        )

        # GSI for category-based queries
        inventory_table.add_global_secondary_index(
            index_name="category-index",
            partition_key=dynamodb.Attribute(
                name="category",
                type=dynamodb.AttributeType.STRING,
            ),
            sort_key=dynamodb.Attribute(
                name="product_id",
                type=dynamodb.AttributeType.STRING,
            ),
            projection_type=dynamodb.ProjectionType.ALL,
        )

        # -- ElastiCache Redis -----------------------------------------------
        # Shared cache for product catalog reads.
        # All OrderService instances read from the same Redis node.
        # Survives individual instance restarts - fixes Week 3 Scenario B.
        redis_subnet_group = elasticache.CfnSubnetGroup(
            self, "RedisSubnetGroup",
            description="Redis subnet group for Week 6 lab",
            subnet_ids=vpc.select_subnets(
                subnet_type=ec2.SubnetType.PRIVATE_ISOLATED
            ).subnet_ids,
        )

        redis_cluster = elasticache.CfnCacheCluster(
            self, "RedisCluster",
            cache_node_type="cache.t3.micro",
            engine="redis",
            num_cache_nodes=1,
            cluster_name="week6-redis",
            cache_subnet_group_name=redis_subnet_group.ref,
            vpc_security_group_ids=[redis_sg.security_group_id],
            auto_minor_version_upgrade=True,
        )

        # ~dk issue here: CloudFormation tokens sometimes don't resolve correctly 
        # when passed through a helper function like make_service(). So I use the
        # attribute directly instead of through the variable redis_endpoint.
        redis_endpoint = redis_cluster.attr_redis_endpoint_address
        redis_port = "6379"


        # -- ECS Cluster -----------------------------------------------------
        cluster = ecs.Cluster(
            self, "DataStorageCluster",
            vpc=vpc,
            cluster_name="info7375-week6",
            container_insights=True,
        )

        # -- Internal ALB -----------------------------------------------------
        internal_alb_sg = ec2.SecurityGroup(
            self, "InternalAlbSg", vpc=vpc,
            description="Internal ALB for service-to-service calls",
            allow_all_outbound=True,
        )

        internal_alb = elbv2.ApplicationLoadBalancer(
            self, "InternalAlb",
            vpc=vpc,
            internet_facing=False,
            security_group=internal_alb_sg,
            vpc_subnets=ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
            ),
        )

        # -- Shared IAM task role ---------------------------------------------
        task_role = iam.Role(
            self, "EcsTaskRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "CloudWatchAgentServerPolicy"
                ),
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "AmazonS3ReadOnlyAccess"
                ),
            ],
        )

        #~dk Nice try.... does not work :-(
        # store the endpoint in SSM
        #redis_endpoint_param = ssm.StringParameter(
        #    self, "RedisEndpointParam",
        #    parameter_name="/info7375/week6/redis-endpoint",
        #    string_value=redis_cluster.attr_redis_endpoint_address,
        #    description="ElastiCache Redis endpoint for Week 6 lab",
        #)
        #
        #~dk
        #redis_endpoint_param.grant_read(task_role)

        # DynamoDB access for InventoryService task role
        inventory_table.grant_read_write_data(task_role)

        # Aurora secret access
        aurora_secret.grant_read(task_role)

        # -- Helper: make a Fargate service ----------------------------------
        def make_service(
            name: str,
            port: int,
            cpu: int = 256,
            memory: int = 512,
            desired_count: int = 1,
            environment: dict = {},
            secrets: dict = {},
        ):
            log_group = logs.LogGroup(
                self, "{}LogGroup".format(name),
                log_group_name="/info7375/week6/{}".format(name.lower()),
                retention=logs.RetentionDays.ONE_WEEK,
                removal_policy=cdk.RemovalPolicy.DESTROY,
            )

            task_def = ecs.FargateTaskDefinition(
                self, "{}TaskDef".format(name),
                cpu=cpu,
                memory_limit_mib=memory,
                task_role=task_role,
            )

            container = task_def.add_container(
                name,
                image=ecs.ContainerImage.from_asset(
                    "../services/{}".format(
                        name.lower().replace("service", "_service")
                    )
                ),
                essential=True,
                port_mappings=[ecs.PortMapping(container_port=port)],
                logging=ecs.LogDrivers.aws_logs(
                    stream_prefix=name.lower(),
                    log_group=log_group,
                ),
                environment={
                    "PORT": str(port),
                    "LOG_LEVEL": "INFO",
                    **environment,
                },
                secrets={
                    "AURORA_SECRET": ecs.Secret.from_secrets_manager(aurora_secret),
                    **secrets,
                },
                health_check=ecs.HealthCheck(
                    command=["CMD-SHELL",
                             "curl -f http://localhost:{}/health || exit 1".format(port)],
                    interval=cdk.Duration.seconds(30),
                    timeout=cdk.Duration.seconds(5),
                    retries=3,
                    start_period=cdk.Duration.seconds(60),
                ),
            )

            svc_sg = ec2.SecurityGroup(
                self, "{}Sg".format(name), vpc=vpc,
                description="{} ECS service security group".format(name),
                allow_all_outbound=True,
            )
            svc_sg.add_ingress_rule(
                internal_alb_sg,
                ec2.Port.tcp(port),
                "{} from internal ALB".format(name),
            )

            # Allow service to reach Aurora
            aurora_sg.add_ingress_rule(
                svc_sg,
                ec2.Port.tcp(5432),
                "Postgres from {}".format(name),
            )

            # Allow service to reach Redis
            redis_sg.add_ingress_rule(
                svc_sg,
                ec2.Port.tcp(6379),
                "Redis from {}".format(name),
            )

            service = ecs.FargateService(
                self, "{}Service".format(name),
                cluster=cluster,
                task_definition=task_def,
                desired_count=desired_count,
                security_groups=[svc_sg],
                vpc_subnets=ec2.SubnetSelection(
                    subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
                ),
                assign_public_ip=False,
                service_name=name.lower(),
                cloud_map_options=ecs.CloudMapOptions(
                    cloud_map_namespace=namespace,
                    name=name.lower(),
                ),
                enable_execute_command=True,
            )

            return service, svc_sg, log_group

        # -- PaymentService (unchanged from Week 4) ---------------------------
        payment_service, payment_sg, payment_logs = make_service(
            "PaymentService",
            port=8001,
            environment={
                "PAYMENT_STUB_FAIL_RATE": "0",
                "PAYMENT_STUB_LATENCY_MS": "50",
            },
        )

        payment_tg = elbv2.ApplicationTargetGroup(
            self, "PaymentTg",
            vpc=vpc, port=8001,
            protocol=elbv2.ApplicationProtocol.HTTP,
            target_type=elbv2.TargetType.IP,
            targets=[payment_service],
            health_check=elbv2.HealthCheck(
                path="/health",
                healthy_http_codes="200",
                interval=cdk.Duration.seconds(30),
            ),
            deregistration_delay=cdk.Duration.seconds(10),
        )

        # -- ShippingService (unchanged from Week 4) ---------------------------
        shipping_service, shipping_sg, shipping_logs = make_service(
            "ShippingService",
            port=8002,
            environment={
                "SHIPPING_LATENCY_MS": "10",
            },
        )

        shipping_tg = elbv2.ApplicationTargetGroup(
            self, "ShippingTg",
            vpc=vpc, port=8002,
            protocol=elbv2.ApplicationProtocol.HTTP,
            target_type=elbv2.TargetType.IP,
            targets=[shipping_service],
            health_check=elbv2.HealthCheck(
                path="/health",
                healthy_http_codes="200",
                interval=cdk.Duration.seconds(30),
            ),
            deregistration_delay=cdk.Duration.seconds(10),
        )

        # -- InventoryService (NEW - owns DynamoDB) ----------------------------
        inventory_service, inventory_sg, inventory_logs = make_service(
            "InventoryService",
            port=8003,
            cpu=256,
            memory=512,
            environment={
                "INVENTORY_TABLE": inventory_table.table_name,
                "INVENTORY_TABLE_GSI": "category-index",
                # Scenario D: set low to trigger throttling
                # Switch to PROVISIONED billing and set this
                "DYNAMODB_MAX_RETRIES": "3",
            },
        )

        inventory_tg = elbv2.ApplicationTargetGroup(
            self, "InventoryTg",
            vpc=vpc, port=8003,
            protocol=elbv2.ApplicationProtocol.HTTP,
            target_type=elbv2.TargetType.IP,
            targets=[inventory_service],
            health_check=elbv2.HealthCheck(
                path="/health",
                healthy_http_codes="200",
                interval=cdk.Duration.seconds(30),
            ),
            deregistration_delay=cdk.Duration.seconds(10),
        )

        # -- OrderService (uses Aurora + Redis + calls InventoryService) -------
        # ~dk hack: REDIS_HOST removed
        # ~dk changed cpu=512 to cpu=1024 because TA noted OrderService showed CPU at 
        # 99.7% on 0.5 vCPU, doubling should bring it under 50% at the same load, giving 
        # headroom for the order processing work, to handle 100/s without CPU saturation
        # ~dk `AURORA_READER_HOST` is passed to OrderService but no second SQLAlchemy 
        # engine reads from it. All queries go to the writer. The replica lag metric is 
        # still visible in CloudWatch during a write spike, but the stale read scenario 
        # (customer sees missing order) cannot be demonstrated without adding a reader 
        # engine to OrderService. This is a future improvement.
        # Note that Fargate requires specific CPU/memory combinations. Valid combinations
        # for 1024 CPU (1 vCPU) are: 2048, 3072, 4096 MB memory.
        order_service, order_sg, order_logs = make_service(
            "OrderService",
            port=8000,
            cpu=2048,         # Hardware Scaling: Upgraded from 1 vCPU (1024) to 2 vCPU (2048)
            memory=4096,      # Hardware Scaling: Upgraded from 2048 MB to 4096 MB RAM
            desired_count=2,  # Hardware Scaling: Upgraded from 1 task to 2 tasks (ALB load balancing)
            environment={
                "INVENTORY_SERVICE_URL": "http://{}:8003".format(
                    internal_alb.load_balancer_dns_name
                ),
                "PAYMENT_SERVICE_URL": "http://{}:8001".format(
                    internal_alb.load_balancer_dns_name
                ),
                "SHIPPING_SERVICE_URL": "http://{}:8002".format(
                    internal_alb.load_balancer_dns_name
                ),
                #"REDIS_HOST": redis_cluster.attr_redis_endpoint_address, #does not work
                # REDIS_HOST intentionally omitted - set via hotswap after deploy
                #"REDIS_HOST": "week6-redis.e87eg8.0001.use1.cache.amazonaws.com", #(looks like this) hard-coded, works but need to deploy, find endpoint, replace, cdk deploy --hotswap
                #"REDIS_HOST": "actual-endpoint-from-output.cache.amazonaws.com",
                #~dk replaced:
                #"REDIS_HOST": "week6-redis.e87eg8.0001.use1.cache.amazonaws.com",
                # with:
                "REDIS_HOST": "week6-redis.fhct2b.0001.use1.cache.amazonaws.com",
                "REDIS_PORT": "6379",
                "REDIS_TTL_SECONDS": "300",
                "DB_POOL_SIZE": "30",          # Hardware Scaling: Upgraded pool size from 20 to 30
                "DB_POOL_MAX_OVERFLOW": "10",  # Hardware Scaling: Upgraded max overflow from 5 to 10
                "PAYMENT_TIMEOUT_S": "3.0",
                "SHIPPING_TIMEOUT_S": "3.0",
                "INVENTORY_TIMEOUT_S": "2.0",
                "AURORA_READER_HOST": aurora_cluster.cluster_read_endpoint.hostname,
            },
            secrets={
                "AURORA_SECRET": ecs.Secret.from_secrets_manager(aurora_secret),
                #"REDIS_HOST": ecs.Secret.from_ssm_parameter(redis_endpoint_param), #~dk also does not work
            },
        )

        # Allow OrderService to reach internal ALB
        order_sg.add_ingress_rule(
            ec2.Peer.any_ipv4(),
            ec2.Port.tcp(8000),
            "OrderService from public ALB",
        )
        internal_alb_sg.add_ingress_rule(
            order_sg, ec2.Port.tcp(8001), "Payment from OrderService"
        )
        internal_alb_sg.add_ingress_rule(
            order_sg, ec2.Port.tcp(8002), "Shipping from OrderService"
        )
        internal_alb_sg.add_ingress_rule(
            order_sg, ec2.Port.tcp(8003), "Inventory from OrderService"
        )

        # -- Internal ALB listeners ---------------------------------------------
        internal_alb.add_listener(
            "PaymentListener",
            port=8001,
            protocol=elbv2.ApplicationProtocol.HTTP,
            default_target_groups=[payment_tg],
        )
        internal_alb.add_listener(
            "ShippingListener",
            port=8002,
            protocol=elbv2.ApplicationProtocol.HTTP,
            default_target_groups=[shipping_tg],
        )
        internal_alb.add_listener(
            "InventoryListener",
            port=8003,
            protocol=elbv2.ApplicationProtocol.HTTP,
            default_target_groups=[inventory_tg],
        )

        # -- Public ALB --------------------------------------------------------
        public_alb_sg = ec2.SecurityGroup(
            self, "PublicAlbSg", vpc=vpc,
            description="Public ALB: internet to OrderService",
            allow_all_outbound=True,
        )
        public_alb_sg.add_ingress_rule(
            ec2.Peer.any_ipv4(), ec2.Port.tcp(80), "HTTP from internet"
        )

        public_alb = elbv2.ApplicationLoadBalancer(
            self, "PublicAlb",
            vpc=vpc,
            internet_facing=True,
            security_group=public_alb_sg,
        )

        order_tg = elbv2.ApplicationTargetGroup(
            self, "OrderTg",
            vpc=vpc, port=8000,
            protocol=elbv2.ApplicationProtocol.HTTP,
            target_type=elbv2.TargetType.IP,
            targets=[order_service],
            health_check=elbv2.HealthCheck(
                path="/health",
                healthy_http_codes="200",
                interval=cdk.Duration.seconds(30),
                healthy_threshold_count=2,
                unhealthy_threshold_count=3,
            ),
            deregistration_delay=cdk.Duration.seconds(30),
        )

        public_alb.add_listener(
            "PublicListener",
            port=80,
            default_target_groups=[order_tg],
        )

        # -- CloudWatch alarms --------------------------------------------------
        alert_topic = sns.Topic(
            self, "AlertTopic",
            display_name="INFO7375-Week6-Alerts",
        )

        # Aurora replica lag - key Scenario C metric
        cw.Alarm(
            self, "ReplicaLagAlarm",
            alarm_name="Week6-Aurora-ReplicaLag",
            alarm_description="Aurora replica lag > 1s - reads may return stale data",
            metric=cw.Metric(
                namespace="AWS/RDS",
                metric_name="AuroraReplicaLag",
                dimensions_map={
                    "DBClusterIdentifier": aurora_cluster.cluster_identifier
                },
                period=cdk.Duration.minutes(1),
                statistic="Maximum",
            ),
            threshold=1000,  # milliseconds
            evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # DynamoDB throttle events - Scenario D
        cw.Alarm(
            self, "DynamoThrottleAlarm",
            alarm_name="Week6-DynamoDB-Throttles",
            alarm_description="DynamoDB write throttles - InventoryService degraded",
            metric=cw.Metric(
                namespace="AWS/DynamoDB",
                metric_name="WriteThrottleEvents",
                dimensions_map={"TableName": inventory_table.table_name},
                period=cdk.Duration.minutes(1),
                statistic="Sum",
            ),
            threshold=5,
            evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # Redis cache hit rate - should stay high (>0.8)
        cw.Alarm(
            self, "RedisCacheHitAlarm",
            alarm_name="Week6-Redis-LowCacheHit",
            alarm_description="Redis cache hit rate low - increased DB load",
            metric=cw.Metric(
                namespace="AWS/ElastiCache",
                metric_name="CacheHitRate",
                dimensions_map={"CacheClusterId": "week6-redis"},
                period=cdk.Duration.minutes(5),
                statistic="Average",
            ),
            threshold=0.5,
            evaluation_periods=3,
            comparison_operator=cw.ComparisonOperator.LESS_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # Public ALB 5xx
        #cw.Alarm(
        #    self, "PublicAlb5xxAlarm",
        #    alarm_name="Week6-PublicAlb-5xx",
        #    metric=cw.Metric(
        #        namespace="AWS/ApplicationELB",
        #        metric_name="HTTPCode_Target_5XX_Count",
        #        dimensions_map={
        #            "LoadBalancer": public_alb.load_balancer_full_name
        #        },
        #        period=cdk.Duration.minutes(1),
        #        statistic="Sum",
        #    ),
        #    threshold=10,
        #    evaluation_periods=2,
        #    comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
        #    treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        #).add_alarm_action(cw_actions.SnsAction(alert_topic))

        #~dk
        # Public ALB 5xx - watches BOTH target and ELB-generated errors
        # HTTPCode_Target_5XX_Count: errors returned by backend tasks
        # HTTPCode_ELB_5XX_Count: errors generated by ALB itself (no backend available)
        # Socket timeouts appear in neither metric - visible only in Artillery output
        cw.Alarm(
            self, "PublicAlb5xxAlarm",
            alarm_name="Week6-PublicAlb-5xx",
            metric=cw.MathExpression(
                expression="target5xx + elb5xx",
                using_metrics={
                    "target5xx": cw.Metric(
                        namespace="AWS/ApplicationELB",
                        metric_name="HTTPCode_Target_5XX_Count",
                        dimensions_map={"LoadBalancer": public_alb.load_balancer_full_name},
                        period=cdk.Duration.minutes(1),
                        statistic="Sum",
                    ),
                    "elb5xx": cw.Metric(
                        namespace="AWS/ApplicationELB",
                        metric_name="HTTPCode_ELB_5XX_Count",
                        dimensions_map={"LoadBalancer": public_alb.load_balancer_full_name},
                        period=cdk.Duration.minutes(1),
                        statistic="Sum",
                    ),
                },
            ),
            threshold=10,
            evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # -- CloudWatch Dashboard -----------------------------------------------
        #~dk replaced
        #cw.GraphWidget(
        #    title="Public ALB - 5xx errors",
        #    left=[cw.Metric(
        #        namespace="AWS/ApplicationELB",
        #        metric_name="HTTPCode_Target_5XX_Count",
        #        dimensions_map={
        #            "LoadBalancer": public_alb.load_balancer_full_name
        #        },
        #        period=cdk.Duration.minutes(1), statistic="Sum",
        #    )],
        #    width=8,
        #),
        # with further below
        dashboard = cw.Dashboard(
            self, "DataStorageDashboard",
            dashboard_name="INFO7375-Week6-DataStorage",
        )

        dashboard.add_widgets(
            # Row 1: public ALB
            cw.GraphWidget(
                title="Public ALB - request count",
                left=[cw.Metric(
                    namespace="AWS/ApplicationELB",
                    metric_name="RequestCount",
                    dimensions_map={
                        "LoadBalancer": public_alb.load_balancer_full_name
                    },
                    period=cdk.Duration.minutes(1), statistic="Sum",
                )],
                width=8,
            ),
            cw.GraphWidget(
                title="Public ALB - p50 / p99 latency (s)",
                left=[
                    cw.Metric(
                        namespace="AWS/ApplicationELB",
                        metric_name="TargetResponseTime",
                        dimensions_map={
                            "LoadBalancer": public_alb.load_balancer_full_name
                        },
                        period=cdk.Duration.minutes(1),
                        statistic="p50", label="p50",
                    ),
                    cw.Metric(
                        namespace="AWS/ApplicationELB",
                        metric_name="TargetResponseTime",
                        dimensions_map={
                            "LoadBalancer": public_alb.load_balancer_full_name
                        },
                        period=cdk.Duration.minutes(1),
                        statistic="p99", label="p99",
                    ),
                ],
                width=8,
            ),
            cw.GraphWidget(
                title="Public ALB - 5xx errors (target + ELB)",
                left=[
                    cw.Metric(
                        namespace="AWS/ApplicationELB",
                        metric_name="HTTPCode_Target_5XX_Count",
                        dimensions_map={"LoadBalancer": public_alb.load_balancer_full_name},
                        period=cdk.Duration.minutes(1), statistic="Sum",
                        label="Target 5xx",
                    ),
                    cw.Metric(
                        namespace="AWS/ApplicationELB",
                        metric_name="HTTPCode_ELB_5XX_Count",
                        dimensions_map={"LoadBalancer": public_alb.load_balancer_full_name},
                        period=cdk.Duration.minutes(1), statistic="Sum",
                        label="ELB 5xx",
                    ),
                ],
                width=8,
            ),
            # Row 2: THE KEY WEEK 6 PANEL - storage tier health
            cw.GraphWidget(
                title="Aurora replica lag (ms) - Scenario C instrument",
                left=[cw.Metric(
                    namespace="AWS/RDS",
                    metric_name="AuroraReplicaLag",
                    dimensions_map={
                        "DBClusterIdentifier": aurora_cluster.cluster_identifier
                    },
                    period=cdk.Duration.minutes(1), statistic="Maximum",
                )],
                width=8,
            ),
            cw.GraphWidget(
                title="DynamoDB - read/write capacity consumed",
                left=[
                    cw.Metric(
                        namespace="AWS/DynamoDB",
                        metric_name="ConsumedWriteCapacityUnits",
                        dimensions_map={"TableName": inventory_table.table_name},
                        period=cdk.Duration.minutes(1),
                        statistic="Sum", label="writes",
                    ),
                    cw.Metric(
                        namespace="AWS/DynamoDB",
                        metric_name="ConsumedReadCapacityUnits",
                        dimensions_map={"TableName": inventory_table.table_name},
                        period=cdk.Duration.minutes(1),
                        statistic="Sum", label="reads",
                    ),
                ],
                width=8,
            ),
            cw.GraphWidget(
                title="Redis - cache hit rate (target >0.8)",
                left=[cw.Metric(
                    namespace="AWS/ElastiCache",
                    metric_name="CacheHitRate",
                    dimensions_map={"CacheClusterId": "week6-redis"},
                    period=cdk.Duration.minutes(1), statistic="Average",
                )],
                width=8,
            ),
            # Row 3: ECS
            cw.GraphWidget(
                title="ECS CPU - all services (%)",
                left=[
                    cw.Metric(
                        namespace="AWS/ECS",
                        metric_name="CPUUtilization",
                        dimensions_map={
                            "ClusterName": cluster.cluster_name,
                            "ServiceName": "orderservice",
                        },
                        period=cdk.Duration.minutes(1),
                        statistic="Average", label="OrderService",
                    ),
                    cw.Metric(
                        namespace="AWS/ECS",
                        metric_name="CPUUtilization",
                        dimensions_map={
                            "ClusterName": cluster.cluster_name,
                            "ServiceName": "inventoryservice",
                        },
                        period=cdk.Duration.minutes(1),
                        statistic="Average", label="InventoryService",
                    ),
                    cw.Metric(
                        namespace="AWS/ECS",
                        metric_name="CPUUtilization",
                        dimensions_map={
                            "ClusterName": cluster.cluster_name,
                            "ServiceName": "paymentservice",
                        },
                        period=cdk.Duration.minutes(1),
                        statistic="Average", label="PaymentService",
                    ),
                    cw.Metric(
                        namespace="AWS/ECS",
                        metric_name="CPUUtilization",
                        dimensions_map={
                            "ClusterName": cluster.cluster_name,
                            "ServiceName": "shippingservice",
                        },
                        period=cdk.Duration.minutes(1),
                        statistic="Average", label="ShippingService",
                    ),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Aurora DB connections",
                left=[cw.Metric(
                    namespace="AWS/RDS",
                    metric_name="DatabaseConnections",
                    dimensions_map={
                        "DBClusterIdentifier": aurora_cluster.cluster_identifier
                    },
                    period=cdk.Duration.minutes(1), statistic="Sum",
                )],
                width=12,
            ),
            # Row 4: DynamoDB throttles and Redis memory
            cw.GraphWidget(
                title="DynamoDB throttle events - Scenario D instrument",
                left=[
                    cw.Metric(
                        namespace="AWS/DynamoDB",
                        metric_name="WriteThrottleEvents",
                        dimensions_map={"TableName": inventory_table.table_name},
                        period=cdk.Duration.minutes(1),
                        statistic="Sum", label="write throttles",
                    ),
                    cw.Metric(
                        namespace="AWS/DynamoDB",
                        metric_name="ReadThrottleEvents",
                        dimensions_map={"TableName": inventory_table.table_name},
                        period=cdk.Duration.minutes(1),
                        statistic="Sum", label="read throttles",
                    ),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Redis - memory and connections",
                left=[cw.Metric(
                    namespace="AWS/ElastiCache",
                    metric_name="BytesUsedForCache",
                    dimensions_map={"CacheClusterId": "week6-redis"},
                    period=cdk.Duration.minutes(1), statistic="Average",
                    label="bytes used",
                )],
                width=12,
            ),
        )

        # -- Outputs -----------------------------------------------------------
        cdk.CfnOutput(self, "PublicAlbDns",
                      value=public_alb.load_balancer_dns_name,
                      description="Public endpoint - same interface as Weeks 3 and 4")
        cdk.CfnOutput(self, "InternalAlbDns",
                      value=internal_alb.load_balancer_dns_name,
                      description="Internal ALB - inventory, payment, shipping")
        cdk.CfnOutput(self, "ClusterName",
                      value=cluster.cluster_name,
                      description="ECS cluster name")
        cdk.CfnOutput(self, "AuroraSecretArn",
                      value=aurora_secret.secret_arn,
                      description="Aurora credentials in Secrets Manager")
        cdk.CfnOutput(self, "AuroraWriterEndpoint",
                      value=aurora_cluster.cluster_endpoint.hostname,
                      description="Aurora writer endpoint - for OrderService")
        cdk.CfnOutput(self, "AuroraReaderEndpoint",
                      value=aurora_cluster.cluster_read_endpoint.hostname,
                      description="Aurora reader endpoint - Scenario C")
        cdk.CfnOutput(self, "InventoryTableName",
                      value=inventory_table.table_name,
                      description="DynamoDB inventory table")
        cdk.CfnOutput(self, "RedisEndpoint",
                      value=redis_endpoint,
                      description="ElastiCache Redis endpoint")
        cdk.CfnOutput(self, "DashboardUrl",
                      value="https://{}.console.aws.amazon.com/cloudwatch/home#dashboards:name=INFO7375-Week6-DataStorage".format(
                          self.region
                      ),
                      description="CloudWatch dashboard")
