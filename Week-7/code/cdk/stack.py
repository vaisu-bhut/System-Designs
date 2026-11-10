"""
Week 7 - CDN and Edge
Infrastructure: CloudFront distribution in front of a single FastAPI
origin (CatalogService on ECS Fargate), an S3 static-assets origin, an
S3 fallback origin for failover, and two Lambda@Edge functions.

SPEC markers below indicate values students must choose and justify in
Part 1 of the assignment BEFORE building.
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
    aws_s3 as s3,
    aws_s3_deployment as s3_deployment,
    aws_lambda as _lambda,
    aws_iam as iam,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_cloudwatch as cloudwatch,
)
from constructs import Construct

ASSETS_DIR = os.path.join(os.path.dirname(__file__), "assets")


class Week7CdnEdgeStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # -------------------------------------------------------------
        # Networking - fresh VPC. Prior week's VPC must be destroyed
        # before this one deploys (5 VPC per-region default limit).
        # -------------------------------------------------------------
        vpc = ec2.Vpc(
            self,
            "Week7Vpc",
            max_azs=2,
            nat_gateways=1,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24
                ),
                ec2.SubnetConfiguration(
                    name="private",
                    subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS,
                    cidr_mask=24,
                ),
            ],
        )

        cluster = ecs.Cluster(self, "Week7Cluster", vpc=vpc, container_insights=True)

        # -------------------------------------------------------------
        # CatalogService - the CDN origin. One service this week; the
        # lesson is the caching layer, not service topology.
        # -------------------------------------------------------------
        #~dk No no, no desired_count=2, that would be too confusing because,
        # for example, Break scenario A toggling poison mode woul donly toggle
        # one of the services. So, I changed it to desired_count=1
        catalog_service = ecs_patterns.ApplicationLoadBalancedFargateService(
            self,
            "CatalogService",
            cluster=cluster,
            cpu=256,
            memory_limit_mib=512,
            desired_count=1,
            listener_port=80,
            public_load_balancer=True,
            # ECS exec for debugging during Break phase, consistent with
            # every prior week's stacks. This is a constructor prop on
            # ApplicationLoadBalancedFargateService, not a post-creation
            # method call on the underlying FargateService.
            enable_execute_command=True,
            # Fail the deployment quickly (instead of waiting up to 3 hours) if tasks keep failing to start.
            circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
            task_image_options=ecs_patterns.ApplicationLoadBalancedTaskImageOptions(
                image=ecs.ContainerImage.from_asset(
                    os.path.join(os.path.dirname(__file__), "..", "services", "catalog_service")
                ),
                container_port=8000,
                environment={
                    # SPEC: listing/detail TTL in seconds. This is the
                    # origin-side default; the CloudFront cache policy
                    # min/max TTL (below) can clamp it further.
                    "LISTING_MAX_AGE_S": "30",
                    "DETAIL_MAX_AGE_S": "30",
                    "CATALOG_FAIL_MODE": "false",
                    "CATALOG_POISON_MODE": "false",
                    "ORIGIN_LATENCY_MS": "0",
                },
            ),
        )
        catalog_service.target_group.configure_health_check(
            path="/health",
            healthy_threshold_count=2,
            unhealthy_threshold_count=3,
            interval=Duration.seconds(15),
            timeout=Duration.seconds(5),
        )
        # -------------------------------------------------------------
        # S3 origins: static assets, and the fallback/failover origin.
        # -------------------------------------------------------------
        static_bucket = s3.Bucket(
            self,
            "StaticAssetsBucket",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
        )
        s3_deployment.BucketDeployment(
            self,
            "StaticAssetsDeployment",
            sources=[s3_deployment.Source.asset(os.path.join(ASSETS_DIR, "static"))],
            destination_bucket=static_bucket,
            destination_key_prefix="static/",
        )

        fallback_bucket = s3.Bucket(
            self,
            "FallbackOriginBucket",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
        )

        #~dk
        #s3_deployment.BucketDeployment(
        #    self,
        #    "FallbackOriginDeployment",
        #    sources=[s3_deployment.Source.asset(os.path.join(ASSETS_DIR, "fallback"))],
        #    destination_bucket=fallback_bucket,
        #)

        s3_deployment.BucketDeployment(
            self,
            "FallbackOriginDeployment",
            sources=[s3_deployment.Source.data(
                "products",
                open(os.path.join(ASSETS_DIR, "fallback", "fallback-catalog.json")).read(),
            )],
            destination_bucket=fallback_bucket,
            content_type="application/json",
        )

        # -------------------------------------------------------------
        # Lambda@Edge functions. Must live in us-east-1 (this stack's
        # region already), and their execution role must trust both
        # lambda.amazonaws.com and edgelambda.amazonaws.com.
        # -------------------------------------------------------------
        edge_role = iam.Role(
            self,
            "EdgeLambdaRole",
            assumed_by=iam.CompositePrincipal(
                iam.ServicePrincipal("lambda.amazonaws.com"),
                iam.ServicePrincipal("edgelambda.amazonaws.com"),
            ),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(
                    "service-role/AWSLambdaBasicExecutionRole"
                )
            ],
        )

        viewer_request_fn = _lambda.Function(
            self,
            "ViewerRequestFn",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="index.handler",
            code=_lambda.Code.from_asset(
                os.path.join(os.path.dirname(__file__), "..", "lambda_edge", "viewer_request")
            ),
            role=edge_role,
            # Lambda@Edge viewer-request/response hard limits: 5s / 128MB.
            timeout=Duration.seconds(5),
            memory_size=128,
        )
        viewer_request_version = viewer_request_fn.current_version

        origin_response_fn = _lambda.Function(
            self,
            "OriginResponseFn",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="index.handler",
            code=_lambda.Code.from_asset(
                os.path.join(os.path.dirname(__file__), "..", "lambda_edge", "origin_response")
            ),
            role=edge_role,
            timeout=Duration.seconds(5),
            memory_size=128,
        )
        origin_response_version = origin_response_fn.current_version

        # -------------------------------------------------------------
        # CloudFront distribution.
        # -------------------------------------------------------------
        alb_origin = origins.LoadBalancerV2Origin(
            catalog_service.load_balancer,
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTP_ONLY,
            # SPEC: origin read timeout. Too high and a slow origin holds
            # the CloudFront-to-origin connection open; too low and a
            # briefly slow (not down) origin looks like a hard failure.
            read_timeout=Duration.seconds(10),
        )
        static_origin = origins.S3Origin(static_bucket)
        fallback_origin = origins.S3Origin(fallback_bucket)

        # Origin group: primary is the ALB, fallback is the static S3
        # snapshot. Scenario B (origin failover) exercises this.
        catalog_origin_group = origins.OriginGroup(
            primary_origin=alb_origin,
            fallback_origin=fallback_origin,
            # SPEC: which status codes should trigger failover. 500-504
            # covers hard failures; deliberately does NOT include 404,
            # since a missing product should not fail the whole catalog
            # over to a stale snapshot.
            fallback_status_codes=[500, 502, 503, 504],
        )

        # Cache policy for /products* - respects the origin's
        # Cache-Control header (clamped by min/max TTL here), which is
        # what makes Scenario A (poisoned Cache-Control) and Scenario C
        # (TTL misconfiguration) both visible and explainable.
        products_cache_policy = cloudfront.CachePolicy(
            self,
            "ProductsCachePolicy",
            # SPEC: min/default/max TTL. Defaults below are deliberately
            # NOT the ones that make Scenario A look clean - the origin
            # sending max-age=3600 during poison-mode will be honored up
            # to max_ttl, students see it live for the full window
            # unless the origin-response Lambda@Edge ceiling is enabled.
            min_ttl=Duration.seconds(0),
            default_ttl=Duration.seconds(30),
            max_ttl=Duration.seconds(3600),
            cookie_behavior=cloudfront.CacheCookieBehavior.none(),
            header_behavior=cloudfront.CacheHeaderBehavior.allow_list("X-Client-Region"),
            query_string_behavior=cloudfront.CacheQueryStringBehavior.none(),
            enable_accept_encoding_gzip=True,
            enable_accept_encoding_brotli=True,
        )

        distribution = cloudfront.Distribution(
            self,
            "Week7Distribution",
            comment="Week7 CDN and Edge - CatalogService",
            default_behavior=cloudfront.BehaviorOptions(
                #~dk
                #origin=catalog_origin_group,
                # The ALB directly, NOT the origin group: CloudFront rejects an origin group on a
                # behavior that allows POST, PUT, PATCH or DELETE, and /health and /admin/* should
                # never fail over to a static snapshot anyway.
                origin=alb_origin,
                # Default behavior covers /health and /admin/* - never
                # cached, so Break-phase state changes (fail-mode,
                # poison-mode, price updates, reset) always reach the
                # origin immediately.
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            ),
            additional_behaviors={
                "/products*": cloudfront.BehaviorOptions(
                    origin=catalog_origin_group,
                    cache_policy=products_cache_policy,
                    allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    edge_lambdas=[
                        cloudfront.EdgeLambda(
                            function_version=viewer_request_version,
                            event_type=cloudfront.LambdaEdgeEventType.VIEWER_REQUEST,
                        ),
                        cloudfront.EdgeLambda(
                            function_version=origin_response_version,
                            event_type=cloudfront.LambdaEdgeEventType.ORIGIN_RESPONSE,
                        ),
                    ],
                ),
                "/static/*": cloudfront.BehaviorOptions(
                    origin=static_origin,
                    cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                    allowed_methods=cloudfront.AllowedMethods.ALLOW_GET_HEAD,
                    viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                ),
            },
        )

        # -------------------------------------------------------------
        # CloudFront additional metrics + CloudWatch dashboard.
        #
        # This week's primary instrument is NOT database CPU (there is
        # no database) - it is CloudFront's cache hit rate. Weeks 3-6
        # taught students to watch RDS/Aurora/DynamoDB metrics to know
        # whether a fix landed; Week 7 has no such signal unless we
        # surface it explicitly. CacheHitRate is an "additional metric"
        # that CloudFront does not emit by default - it requires an
        # explicit MonitoringSubscription (small extra cost, opt-in).
        # -------------------------------------------------------------
        cloudfront.CfnMonitoringSubscription(
            self,
            "DistributionMonitoringSubscription",
            distribution_id=distribution.distribution_id,
            monitoring_subscription=cloudfront.CfnMonitoringSubscription.MonitoringSubscriptionProperty(
                realtime_metrics_subscription_config=cloudfront.CfnMonitoringSubscription.RealtimeMetricsSubscriptionConfigProperty(
                    realtime_metrics_subscription_status="Enabled"
                )
            ),
        )

        # CloudFront metrics always live in us-east-1 in CloudWatch,
        # regardless of which Region issued the request - convenient
        # here since the whole stack is already in us-east-1.
        cf_dimensions = {"Region": "Global", "DistributionId": distribution.distribution_id}

        cache_hit_rate_metric = cloudwatch.Metric(
            namespace="AWS/CloudFront",
            metric_name="CacheHitRate",
            dimensions_map=cf_dimensions,
            region="us-east-1",
            statistic="Average",
            period=Duration.minutes(1),
        )
        requests_metric = cloudwatch.Metric(
            namespace="AWS/CloudFront",
            metric_name="Requests",
            dimensions_map=cf_dimensions,
            region="us-east-1",
            statistic="Sum",
            period=Duration.minutes(1),
        )
        error_rate_4xx = cloudwatch.Metric(
            namespace="AWS/CloudFront",
            metric_name="4xxErrorRate",
            dimensions_map=cf_dimensions,
            region="us-east-1",
            statistic="Average",
            period=Duration.minutes(1),
        )
        error_rate_5xx = cloudwatch.Metric(
            namespace="AWS/CloudFront",
            metric_name="5xxErrorRate",
            dimensions_map=cf_dimensions,
            region="us-east-1",
            statistic="Average",
            period=Duration.minutes(1),
        )
        origin_latency_metric = cloudwatch.Metric(
            namespace="AWS/CloudFront",
            metric_name="OriginLatency",
            dimensions_map=cf_dimensions,
            region="us-east-1",
            statistic="Average",
            period=Duration.minutes(1),
        )

        dashboard = cloudwatch.Dashboard(self, "Week7Dashboard", dashboard_name="Week7-CDN-Edge")
        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title="Cache Hit Rate (THE primary instrument this week)",
                left=[cache_hit_rate_metric],
                width=24,
                height=8,
            ),
        )
        dashboard.add_widgets(
            cloudwatch.GraphWidget(title="Requests", left=[requests_metric], width=12),
            cloudwatch.GraphWidget(
                title="4xx / 5xx Error Rate",
                left=[error_rate_4xx, error_rate_5xx],
                width=12,
            ),
        )
        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title="Origin Latency (CloudFront to ALB)",
                left=[origin_latency_metric],
                width=12,
            ),
            cloudwatch.GraphWidget(
                title="ALB Target Response Time",
                left=[catalog_service.load_balancer.metrics.target_response_time()],
                width=12,
            ),
        )

        # -------------------------------------------------------------
        # Outputs
        # -------------------------------------------------------------
        CfnOutput(self, "DistributionDomainName", value=distribution.distribution_domain_name)
        CfnOutput(self, "DistributionId", value=distribution.distribution_id)
        CfnOutput(self, "AlbDnsName", value=catalog_service.load_balancer.load_balancer_dns_name)
        CfnOutput(self, "StaticBucketName", value=static_bucket.bucket_name)
        CfnOutput(self, "FallbackBucketName", value=fallback_bucket.bucket_name)
        CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        CfnOutput(self, "ServiceName", value=catalog_service.service.service_name)
        CfnOutput(
            self,
            "DashboardUrl",
            value="https://us-east-1.console.aws.amazon.com/cloudwatch/home?region=us-east-1#dashboards:name=Week7-CDN-Edge",
        )
