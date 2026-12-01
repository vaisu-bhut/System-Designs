"""
INFO7375 Week 9 - AWS Email Server + OpenSearch Search & Recommendations Stack
"""
import aws_cdk as cdk
from aws_cdk import (
    aws_apigateway as apigw,
    aws_dynamodb as dynamodb,
    aws_ec2 as ec2,
    aws_iam as iam,
    aws_kinesis as kinesis,
    aws_lambda as lambda_,
    aws_lambda_event_sources as lambda_events,
    aws_logs as logs,
    aws_opensearchservice as opensearch,
    aws_sqs as sqs,
)
from constructs import Construct

DOMAIN_NAME = "week9-email-search"


class EmailSearchStack(cdk.Stack):
    def __init__(self, scope: Construct, id: str, **kwargs):
        super().__init__(scope, id, **kwargs)

        # -- 1. Kinesis Stream (Ingestion backbone from Week 8) --------------
        email_stream = kinesis.Stream(
            self, "EmailStream",
            stream_name="week9-email-stream",
            shard_count=2,
            retention_period=cdk.Duration.hours(24),
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # -- 2. DynamoDB Tables (Authoritative Source of Truth) --------------
        window_table = dynamodb.Table(
            self, "WindowAggregatesTable",
            table_name="week9-window-aggregates",
            partition_key=dynamodb.Attribute(name="window_start", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="metric_name", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        late_table = dynamodb.Table(
            self, "LateAggregatesTable",
            table_name="week9-late-aggregates",
            partition_key=dynamodb.Attribute(name="window_start", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="metric_name", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        watermark_table = dynamodb.Table(
            self, "WatermarkTable",
            table_name="week9-watermarks",
            partition_key=dynamodb.Attribute(name="shard_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        email_inbox_table = dynamodb.Table(
            self, "EmailInboxTable",
            table_name="week9-emails-inbox",
            partition_key=dynamodb.Attribute(name="recipient", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="event_time", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        email_late_table = dynamodb.Table(
            self, "EmailLateTable",
            table_name="week9-emails-late",
            partition_key=dynamodb.Attribute(name="recipient", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="event_time", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        email_quarantine_table = dynamodb.Table(
            self, "EmailQuarantineTable",
            table_name="week9-emails-quarantine",
            partition_key=dynamodb.Attribute(name="message_id", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="received_at", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        email_idempotency_table = dynamodb.Table(
            self, "EmailIdempotencyTable",
            table_name="week9-emails-idempotency",
            partition_key=dynamodb.Attribute(name="message_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # -- 3. SQS Queues ---------------------------------------------------
        late_dlq = sqs.Queue(
            self, "LateEventsDlq",
            queue_name="week9-late-events-dlq",
            retention_period=cdk.Duration.days(14),
        )
        late_queue = sqs.Queue(
            self, "LateEventsQueue",
            queue_name="week9-late-events",
            visibility_timeout=cdk.Duration.seconds(60),
            retention_period=cdk.Duration.days(4),
            dead_letter_queue=sqs.DeadLetterQueue(max_receive_count=3, queue=late_dlq),
        )
        stream_failures = sqs.Queue(
            self, "StreamFailuresQueue",
            queue_name="week9-stream-failures",
            retention_period=cdk.Duration.days(14),
        )

        # -- 4. Amazon OpenSearch Service Domain (Derived Search Index) ------
        domain_resources = f"arn:aws:es:{self.region}:{self.account}:domain/{DOMAIN_NAME}/*"
        search_domain = opensearch.Domain(
            self, "EmailSearchDomain",
            domain_name=DOMAIN_NAME,
            version=opensearch.EngineVersion.OPENSEARCH_3_7,
            capacity=opensearch.CapacityConfig(
                data_nodes=1,
                data_node_instance_type="t3.small.search",
                multi_az_with_standby_enabled=False,
            ),
            ebs=opensearch.EbsOptions(
                enabled=True,
                volume_size=10,
                volume_type=ec2.EbsDeviceVolumeType.GP3,
            ),
            zone_awareness=opensearch.ZoneAwarenessConfig(enabled=False),
            enforce_https=True,
            tls_security_policy=opensearch.TLSSecurityPolicy.TLS_1_2,
            node_to_node_encryption=True,
            encryption_at_rest=opensearch.EncryptionAtRestOptions(enabled=True),
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        search_domain.node.default_child.add_property_override("AccessPolicies", {
            "Version": "2012-10-17",
            "Statement": [{
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{self.account}:root"},
                "Action": "es:ESHttp*",
                "Resource": domain_resources,
            }],
        })

        opensearch_url = f"https://{search_domain.domain_endpoint}"

        # -- 5. Shared Environment -------------------------------------------
        common_env = {
            "CLICKSTREAM_NAME":        email_stream.stream_name,
            "WINDOW_TABLE":            window_table.table_name,
            "LATE_TABLE":              late_table.table_name,
            "WATERMARK_TABLE":         watermark_table.table_name,
            "LATE_QUEUE_URL":          late_queue.queue_url,
            "WINDOW_SIZE_SECONDS":     "60",
            "GRACE_PERIOD_SECONDS":    "30",
            "LOG_LEVEL":               "INFO",
            "EMAIL_INBOX_TABLE":       email_inbox_table.table_name,
            "EMAIL_LATE_TABLE":        email_late_table.table_name,
            "EMAIL_QUARANTINE_TABLE":  email_quarantine_table.table_name,
            "EMAIL_IDEMPOTENCY_TABLE": email_idempotency_table.table_name,
            "OPENSEARCH_URL":          opensearch_url,
            "OPENSEARCH_REGION":       self.region,
        }

        os_iam_policy = iam.PolicyStatement(
            actions=["es:ESHttp*"],
            resources=[domain_resources],
        )

        # -- 6. Lambdas ------------------------------------------------------
        producer_fn = lambda_.Function(
            self, "EventProducer",
            function_name="week9-email-producer",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/event_producer"),
            timeout=cdk.Duration.seconds(10),
            memory_size=128,
            logging_format=lambda_.LoggingFormat.JSON,
            environment=common_env,
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        email_stream.grant_write(producer_fn)
        email_quarantine_table.grant_read_write_data(producer_fn)

        aggregator_fn = lambda_.Function(
            self, "WindowAggregator",
            function_name="week9-email-aggregator",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/window_aggregator"),
            timeout=cdk.Duration.seconds(60),
            memory_size=256,
            logging_format=lambda_.LoggingFormat.JSON,
            environment=common_env,
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        aggregator_fn.add_event_source(
            lambda_events.KinesisEventSource(
                email_stream,
                starting_position=lambda_.StartingPosition.LATEST,
                batch_size=100,
                max_batching_window=cdk.Duration.seconds(5),
                parallelization_factor=1,
                retry_attempts=2,
                bisect_batch_on_error=True,
                on_failure=lambda_events.SqsDlq(stream_failures),
            )
        )
        window_table.grant_read_write_data(aggregator_fn)
        watermark_table.grant_read_write_data(aggregator_fn)
        late_queue.grant_send_messages(aggregator_fn)
        email_inbox_table.grant_read_write_data(aggregator_fn)
        email_late_table.grant_read_write_data(aggregator_fn)
        email_quarantine_table.grant_read_write_data(aggregator_fn)
        email_idempotency_table.grant_read_write_data(aggregator_fn)
        aggregator_fn.add_to_role_policy(os_iam_policy)

        late_handler_fn = lambda_.Function(
            self, "LateDataHandler",
            function_name="week9-late-data-handler",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/late_data_handler"),
            timeout=cdk.Duration.seconds(29),
            memory_size=128,
            logging_format=lambda_.LoggingFormat.JSON,
            environment=common_env,
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        late_handler_fn.add_event_source(
            lambda_events.SqsEventSource(
                late_queue,
                batch_size=10,
                report_batch_item_failures=True,
            )
        )
        late_table.grant_read_write_data(late_handler_fn)

        search_api_fn = lambda_.Function(
            self, "SearchAndRecsApi",
            function_name="week9-search-recs-api",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/search_api"),
            timeout=cdk.Duration.seconds(29),
            memory_size=256,
            logging_format=lambda_.LoggingFormat.JSON,
            environment=common_env,
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        email_inbox_table.grant_read_data(search_api_fn)
        email_late_table.grant_read_data(search_api_fn)
        email_quarantine_table.grant_read_data(search_api_fn)
        search_api_fn.add_to_role_policy(os_iam_policy)

        # -- 7. API Gateway (Ingestion + Search/Recs + Web UI) ---------------
        api = apigw.RestApi(
            self, "EmailSearchApi",
            rest_api_name="week9-email-search-api",
            description="INFO7375 Week 9 - AWS Email Server + OpenSearch Search & Recommendations UI",
            default_cors_preflight_options=apigw.CorsOptions(
                allow_origins=apigw.Cors.ALL_ORIGINS,
                allow_methods=apigw.Cors.ALL_METHODS,
            ),
            deploy_options=apigw.StageOptions(
                stage_name="prod",
                throttling_rate_limit=1000,
                throttling_burst_limit=2000,
                metrics_enabled=True,
            ),
        )

        ui_integration = apigw.LambdaIntegration(search_api_fn, proxy=True)
        producer_integration = apigw.LambdaIntegration(producer_fn, proxy=True)

        # Root UI & /ui
        api.root.add_method("GET", ui_integration)
        api.root.add_resource("ui").add_method("GET", ui_integration)

        # Ingestion endpoints
        api.root.add_resource("events").add_method("POST", producer_integration)
        emails_res = api.root.add_resource("emails")
        emails_res.add_method("POST", producer_integration)
        emails_res.add_method("GET", ui_integration)

        # OpenSearch Search, Recommendations, Readers Seeding, and Stats
        api.root.add_resource("search").add_method("GET", ui_integration)
        api.root.add_resource("recommend").add_method("GET", ui_integration)
        api.root.add_resource("seed-readers").add_method("POST", ui_integration)
        api.root.add_resource("stats").add_method("GET", ui_integration)

        health_res = api.root.add_resource("health")
        health_res.add_method(
            "GET",
            apigw.MockIntegration(
                integration_responses=[apigw.IntegrationResponse(
                    status_code="200",
                    response_templates={"application/json": '{"status":"ok"}'},
                )],
                request_templates={"application/json": '{"statusCode":200}'},
            ),
            method_responses=[apigw.MethodResponse(status_code="200")],
        )

        cdk.Tags.of(self).add("course", "INFO7375")
        cdk.Tags.of(self).add("project", "week9-email-opensearch")

        # -- 8. Outputs ------------------------------------------------------
        cdk.CfnOutput(self, "ApiEndpoint", value=api.url, description="Base URL for API & Artillery replay")
        cdk.CfnOutput(self, "UiUrl", value=api.url, description="Open this URL in your browser for the Email Search & Recs UI")
        cdk.CfnOutput(self, "OpenSearchDomainName", value=DOMAIN_NAME)
        cdk.CfnOutput(self, "OpenSearchDomainUrl", value=opensearch_url)
        cdk.CfnOutput(self, "EmailInboxTableName", value=email_inbox_table.table_name)
