"""
YOUR WAITING ROOM  -  OPTION C (Redis / ElastiCache INCR Counter)
================================================================
Implements Option C (1.08 difficulty coefficient):
- Dedicated VPC with isolated private subnets and NO NAT Gateways (keeps cost $0/day).
- DynamoDB Gateway VPC Endpoint ($0/day) so VPC Lambdas can access the Admissions table.
- ElastiCache Redis cluster (single cache.t3.micro node, $0.41/day, complies with cost_guard.py).
- Lambdas for Join (POST /waiting-room/join) and Status (GET /waiting-room/status/{visitor_id}).
- Permissions and custom dashboard widgets for Redis and waiting room metrics.
"""
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_elasticache as elasticache
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

HANDLERS = Path(__file__).resolve().parent.parent / "lambdas" / "waiting_room"


class WaitingRoom(Construct):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        api: apigw.RestApi,
        admissions_per_second: float = 10,
    ) -> None:
        super().__init__(scope, construct_id)
        self.admissions_per_second = admissions_per_second

        # -- 1. REQUIRED: the table the provided gate reads ------------------------------------------------------
        self.admissions_table = dynamodb.Table(
            self, "Admissions",
            table_name="week5-wr-admissions",
            partition_key=dynamodb.Attribute(name="visitor_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # -- 2. Option C: VPC & ElastiCache Redis ----------------------------------------------------------------
        # Isolated VPC with zero NAT Gateways to satisfy cost_guard ($0 networking cost)
        self.vpc = ec2.Vpc(
            self, "WaitingRoomVpc",
            max_azs=2,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="Isolated",
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED,
                    cidr_mask=24,
                )
            ],
        )

        # Free Gateway VPC Endpoint for DynamoDB so isolated subnets can talk to DynamoDB
        self.vpc.add_gateway_endpoint(
            "DynamoDbGatewayEndpoint",
            service=ec2.GatewayVpcEndpointAwsService.DYNAMODB,
        )

        # Security groups for Lambdas and Redis
        self.lambda_sg = ec2.SecurityGroup(
            self, "WaitingRoomLambdaSg",
            vpc=self.vpc,
            description="Security group for waiting room Lambda functions",
            allow_all_outbound=True,
        )

        self.redis_sg = ec2.SecurityGroup(
            self, "WaitingRoomRedisSg",
            vpc=self.vpc,
            description="Security group for Redis cluster",
            allow_all_outbound=False,
        )
        self.redis_sg.add_ingress_rule(
            self.lambda_sg,
            ec2.Port.tcp(6379),
            "Allow Lambda to access Redis port 6379",
        )

        # Subnet group for ElastiCache
        isolated_subnet_ids = [subnet.subnet_id for subnet in self.vpc.isolated_subnets]
        self.cache_subnet_group = elasticache.CfnSubnetGroup(
            self, "RedisSubnetGroup",
            description="Subnet group for waiting room ElastiCache Redis",
            subnet_ids=isolated_subnet_ids,
        )

        # Single micro node cluster: passes cost_guard (< $1.00/day limit, exactly 1 cache.t3.micro node)
        self.redis = elasticache.CfnCacheCluster(
            self, "RedisCluster",
            engine="redis",
            cache_node_type="cache.t3.micro",
            num_cache_nodes=1,
            cache_subnet_group_name=self.cache_subnet_group.ref,
            vpc_security_group_ids=[self.redis_sg.security_group_id],
        )

        # -- 3. The two Lambda functions -------------------------------------------------------------------------
        env = {
            "ADMISSIONS_TABLE": self.admissions_table.table_name,
            "ADMIT_PER_SECOND": str(int(admissions_per_second)),
            "POLL_INTERVAL_SECONDS": "5",
            "ADMISSION_VALID_SECONDS": "600",
            "REDIS_HOST": self.redis.attr_redis_endpoint_address,
            "REDIS_PORT": self.redis.attr_redis_endpoint_port,
        }
        code = lambda_.Code.from_asset(str(HANDLERS))

        def make_fn(fn_id, function_name, handler):
            return lambda_.Function(
                self, fn_id,
                function_name=function_name,
                runtime=lambda_.Runtime.PYTHON_3_12,
                handler=handler,
                code=code,
                timeout=cdk.Duration.seconds(10),
                memory_size=128,
                environment=env,
                log_retention=logs.RetentionDays.ONE_WEEK,
                vpc=self.vpc,
                vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED),
                security_groups=[self.lambda_sg],
            )

        self.join_fn = make_fn("Join", "week5-wr-join", "join_handler.lambda_handler")
        self.status_fn = make_fn("Status", "week5-wr-status", "status_handler.lambda_handler")

        # Grant access to DynamoDB admissions table
        self.admissions_table.grant_read_write_data(self.status_fn)
        self.admissions_table.grant_read_data(self.join_fn)

        # Dashboard functions list
        self.functions = [self.join_fn, self.status_fn]

        # -- 4. REQUIRED: the two routes -------------------------------------------------------------------------
        waiting_room = api.root.add_resource("waiting-room")
        waiting_room.add_resource("join").add_method("POST", apigw.LambdaIntegration(self.join_fn))
        waiting_room.add_resource("status").add_resource("{visitor_id}").add_method(
            "GET", apigw.LambdaIntegration(self.status_fn)
        )

    def dashboard_widgets(self) -> list:
        """Up to 3 widgets for the dashboard's 'your widgets' row."""
        return [
            cw.GraphWidget(
                title="Admissions Table - Consumed Write & Read Units",
                left=[
                    self.admissions_table.metric_consumed_write_capacity_units(period=cdk.Duration.minutes(1)),
                    self.admissions_table.metric_consumed_read_capacity_units(period=cdk.Duration.minutes(1)),
                ],
                width=8,
            ),
            cw.GraphWidget(
                title="Waiting Room Lambdas - Invocations",
                left=[
                    self.join_fn.metric_invocations(period=cdk.Duration.minutes(1), label="Join Invocations"),
                    self.status_fn.metric_invocations(period=cdk.Duration.minutes(1), label="Status Invocations"),
                ],
                width=8,
            ),
            cw.GraphWidget(
                title="Waiting Room Lambdas - Duration (p95)",
                left=[
                    self.join_fn.metric_duration(period=cdk.Duration.minutes(1), statistic="p95", label="Join Duration p95"),
                    self.status_fn.metric_duration(period=cdk.Duration.minutes(1), statistic="p95", label="Status Duration p95"),
                ],
                width=8,
            ),
        ]
