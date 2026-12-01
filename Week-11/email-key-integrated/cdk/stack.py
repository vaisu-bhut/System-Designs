"""
INFO7375 Week 8 - the mail server (the email edition of the stream processing stack)

Topology:
  POST /emails -> API Gateway -> EventProducer Lambda: the FRONT DOOR (validate; accept, or quarantine with a reason)
                                   |                      \
                                   v                       v
                  Kinesis stream, key = recipient      DynamoDB: quarantine (one item per message_id)
                                   |
                        Kinesis event source (Lambda)
                                   v
                  WindowAggregator Lambda: the DELIVERY AGENT (one-day window, one-hour grace, per-shard watermark)
                      |                                           |
                      v on time                                   v late
         DynamoDB: mail (mailbox, event_time#message_id)    SQS: late-events -> LateDataHandler -> DynamoDB: mail (folder = late)

  GET /mailboxes/{mailbox}/inbox | late | folders/{name}, /quarantine, /search, /stats -> Reader Lambda: the OUTPUT CONTRACT (read only)

KEY DESIGN DECISIONS:
  - Time is event time. Each email carries the date its sender gave it; the replay sends the simulated receipt time as the header
    X-Received-At, and that header, not the wall clock, is the system's clock.
  - A one-day window with a one-hour grace: yesterday's window closes about 01:00 today (by the watermark). Mail dated yesterday that
    arrives after that is LATE and is filed in the LATE folder: placed, never deleted, no reported number rewritten.
  - The watermark is the largest event_time seen on a shard (the original design, kept). It is kept per shard, which is simple and
    has a known hole: in quiet hours a lagging shard delivers some late mail as on time.
  - The mail table is written with a CONDITIONAL put, so a duplicate delivery or a retried batch changes nothing.
  - Recipient = partition key: one mailbox stays in order and the mailboxes spread over the 2 shards.
  - Quarantine keeps metadata and a reason, never the body. Bodies over 200,000 characters cannot be stored (one DynamoDB item
    must stay under 400 KB) and are quarantined as body_too_large.

OPTIONAL: A SEARCH INDEX (off by default; with it off the template is identical to the version without this feature).
  cdk deploy -c search_endpoint=https://search-NAME-XXXXXXXXXXXXXXXXXXXXXXXXXX.REGION.es.amazonaws.com     [-c search_index=week8-mail]
  Turns on: a DynamoDB stream on the mail table (new images), the Indexer Lambda that keeps an OpenSearch index in step with it (batches of up
  to 100, one bulk request each), a queue that records the batches the indexer gave up on, three alarms and three dashboard panels; the Reader
  then answers /search from OpenSearch (whole words) unless asked for engine=dynamodb. The domain is NOT created here: it must already exist,
  in this account, with a public endpoint and IAM access (the Week 9 domain). Existing mail is not in the stream: backfill it with scripts/reindex.py.
  The Lambdas get exactly the permissions they use: the indexer POSTs to _bulk and PUTs the index; the reader POSTs to the index's _search.
"""
import re

import aws_cdk as cdk
from aws_cdk import (
    aws_kinesis as kinesis,
    aws_lambda as lambda_,
    aws_lambda_event_sources as lambda_events,
    aws_dynamodb as dynamodb,
    aws_sqs as sqs,
    aws_apigateway as apigw,
    aws_cloudwatch as cw,
    aws_cloudwatch_actions as cw_actions,
    aws_sns as sns,
    aws_logs as logs,
    aws_iam as iam,
)
from constructs import Construct

# The address of an OpenSearch domain with a public endpoint: search-NAME-<26 letters and digits>.REGION.es.amazonaws.com. The name is 3 to 28
# characters. It is parsed here, not with the CDK's own helper, which keeps the "search-" prefix in the name it returns (an IAM resource built from
# it would never match the domain).
SEARCH_ENDPOINT = re.compile(r"^https://search-(?P<name>[a-z][a-z0-9-]{2,27})-[a-z0-9]{26}\.(?P<region>[a-z0-9-]+)\.es\.amazonaws\.com/?$")


def parse_search_endpoint(endpoint):
    """(domain name, domain region, endpoint without a trailing slash). Raises ValueError for anything that is not such an address."""
    match = SEARCH_ENDPOINT.match(endpoint or "")
    if not match:
        raise ValueError("search_endpoint must look like https://search-NAME-XXXXXXXXXXXXXXXXXXXXXXXXXX.REGION.es.amazonaws.com "
                         f"(a public OpenSearch domain endpoint); got {endpoint!r}")
    return match["name"], match["region"], endpoint.rstrip("/")


class StreamProcessingStack(cdk.Stack):
    def __init__(self, scope: Construct, id: str, **kwargs):
        super().__init__(scope, id, **kwargs)

        # The optional search index (see the docstring): off unless -c search_endpoint=... is given.
        search_endpoint = self.node.try_get_context("search_endpoint")
        search = parse_search_endpoint(search_endpoint) if search_endpoint else None

        # -- Kinesis Data Stream --------------------------------------------
        # 2 shards: enough to show per-shard ordering without global ordering.
        # Each shard supports 1 MB/s or 1000 records/s write.
        clickstream = kinesis.Stream(
            self, "Clickstream",
            stream_name="week8-clickstream",
            shard_count=2,
            retention_period=cdk.Duration.hours(24),
            # CDK keeps a Kinesis stream when the stack is destroyed unless told otherwise.
            # Without this line, "cdk destroy" leaves the stream running (and billing by the
            # shard-hour) and the next deploy fails on the fixed stream name.
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # -- DynamoDB: the mail table ----------------------------------------
        # PK = mailbox (the recipient's address before the @), SK = event_time#message_id.
        # The sort key starts with the time the mail was SENT, so a mailbox reads back in that order, and it is unique per
        # email, so a conditional put makes delivery idempotent. A special item with SK "#stats" holds each mailbox's counters.
        mail_table = dynamodb.Table(
            self, "MailTable",
            table_name="week8-mail",
            partition_key=dynamodb.Attribute(name="mailbox", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
            # With the search index on, every change to a mail item is written to a stream, which the Indexer reads. Enabling a stream on an
            # existing table is an update that needs no interruption (CloudFormation reference); removing it later just turns the stream off.
            stream=dynamodb.StreamViewType.NEW_IMAGE if search else None,
        )

        # -- DynamoDB: quarantine --------------------------------------------
        # Mail that cannot be delivered safely: metadata and a reason, never the body. PK = message_id, so writing the same
        # email twice is harmless.
        quarantine_table = dynamodb.Table(
            self, "QuarantineTable",
            table_name="week8-quarantine",
            partition_key=dynamodb.Attribute(name="message_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # -- DynamoDB: watermark state ---------------------------------------
        # Tracks the maximum event_time seen per shard. Lambda is stateless
        # between invocations, so the watermark must be persisted externally.
        # PK = shard_id
        watermark_table = dynamodb.Table(
            self, "WatermarkTable",
            table_name="week8-watermarks",
            partition_key=dynamodb.Attribute(
                name="shard_id", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # -- SQS: late events queue ------------------------------------------
        late_dlq = sqs.Queue(
            self, "LateEventsDlq",
            queue_name="week8-late-events-dlq",
            retention_period=cdk.Duration.days(14),
        )
        late_queue = sqs.Queue(
            self, "LateEventsQueue",
            queue_name="week8-late-events",
            visibility_timeout=cdk.Duration.seconds(60),
            retention_period=cdk.Duration.days(4),
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=3,
                queue=late_dlq,
            ),
        )

        # -- SQS: records the stream consumer gave up on ---------------------
        # The Kinesis event source mapping retries a failing batch a limited number of
        # times and then DISCARDS the records. Without a destination they vanish with no
        # trace. This queue keeps the details of every discarded batch so a human can
        # inspect and replay them (the messages hold metadata, not the records themselves).
        stream_failures = sqs.Queue(
            self, "StreamFailuresQueue",
            queue_name="week8-stream-failures",
            retention_period=cdk.Duration.days(14),
        )

        # -- Shared environment ----------------------------------------------
        common_env = {
            "CLICKSTREAM_NAME":     clickstream.stream_name,
            "MAIL_TABLE":           mail_table.table_name,
            "QUARANTINE_TABLE":     quarantine_table.table_name,
            "WATERMARK_TABLE":      watermark_table.table_name,
            "LATE_QUEUE_URL":       late_queue.queue_url,
            "WINDOW_SIZE_SECONDS":  "86400",  # a one-day window
            "GRACE_PERIOD_SECONDS": "3600",   # one hour after the window ends before it counts as closed
            "LOG_LEVEL":            "INFO",
        }

        # -- Lambda: EventProducer --------------------------------------------
        producer_fn = lambda_.Function(
            self, "EventProducer",
            function_name="week8-event-producer",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/event_producer"),
            timeout=cdk.Duration.seconds(10),
            memory_size=128,
            environment=common_env,
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        clickstream.grant_write(producer_fn)
        quarantine_table.grant(producer_fn, "dynamodb:PutItem")      # the front door may add to quarantine and nothing else

        # -- Lambda: WindowAggregator -----------------------------------------
        # Triggered by Kinesis. Batch window of 10s OR 100 records, whichever
        # comes first - small enough to keep lab latency observable.
        aggregator_fn = lambda_.Function(
            self, "WindowAggregator",
            function_name="week8-window-aggregator",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/window_aggregator"),
            timeout=cdk.Duration.seconds(60),
            memory_size=256,
            environment=common_env,
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        aggregator_fn.add_event_source(
            lambda_events.KinesisEventSource(
                clickstream,
                starting_position=lambda_.StartingPosition.LATEST,
                batch_size=100,
                max_batching_window=cdk.Duration.seconds(10),
                # Parallelization factor > 1 lets multiple Lambda invocations
                # process different batches from the SAME shard concurrently.
                # This is OFF by default (=1) for the lab baseline - students
                # turn it on in Scenario D to observe out-of-order processing.
                parallelization_factor=1,
                # After 2 retries the records are discarded; on_failure keeps a record of
                # what was discarded instead of losing it silently.
                retry_attempts=2,
                bisect_batch_on_error=True,
                on_failure=lambda_events.SqsDlq(stream_failures),
            )
        )
        mail_table.grant_read_write_data(aggregator_fn)
        watermark_table.grant_read_write_data(aggregator_fn)
        late_queue.grant_send_messages(aggregator_fn)

        # -- Lambda: LateDataHandler ------------------------------------------
        late_handler_fn = lambda_.Function(
            self, "LateDataHandler",
            function_name="week8-late-data-handler",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/late_data_handler"),
            timeout=cdk.Duration.seconds(29),
            memory_size=128,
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
        mail_table.grant_read_write_data(late_handler_fn)

        # -- Lambda: Reader (the output contract) ----------------------------
        # READ ONLY: it gets read permissions on the two tables and nothing else. It stays under API Gateway's 29-second limit.
        reader_fn = lambda_.Function(
            self, "Reader",
            function_name="week8-reader",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/reader"),
            timeout=cdk.Duration.seconds(25),
            memory_size=256,
            environment={
                "MAIL_TABLE":       mail_table.table_name,
                "QUARANTINE_TABLE": quarantine_table.table_name,
                "LOG_LEVEL":        "INFO",
            },
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        mail_table.grant_read_data(reader_fn)
        quarantine_table.grant_read_data(reader_fn)

        # -- API Gateway ----------------------------------------------------
        api = apigw.RestApi(
            self, "EventsApi",
            rest_api_name="week8-events-api",
            description="INFO7375 Week8 - the mail server: POST /emails, and the read API",
            deploy_options=apigw.StageOptions(
                stage_name="prod",
                throttling_rate_limit=1000,
                throttling_burst_limit=2000,
                metrics_enabled=True,
            ),
        )
        emails_resource = api.root.add_resource("emails")
        emails_resource.add_method(
            "POST",
            apigw.LambdaIntegration(producer_fn, proxy=True),
        )

        # The read API: six GET routes, all served by the Reader Lambda.
        reader_integration = apigw.LambdaIntegration(reader_fn, proxy=True)
        mailbox_resource = api.root.add_resource("mailboxes").add_resource("{mailbox}")
        mailbox_resource.add_resource("inbox").add_method("GET", reader_integration)
        mailbox_resource.add_resource("late").add_method("GET", reader_integration)
        mailbox_resource.add_resource("folders").add_resource("{name}").add_method("GET", reader_integration)
        api.root.add_resource("quarantine").add_method("GET", reader_integration)
        api.root.add_resource("search").add_method("GET", reader_integration)
        api.root.add_resource("stats").add_method("GET", reader_integration)

        health_resource = api.root.add_resource("health")
        health_resource.add_method(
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

        # -- CloudWatch Alarms ----------------------------------------------
        alert_topic = sns.Topic(self, "AlertTopic",
                                display_name="INFO7375-Week8-Alerts")

        # Iterator age - THE key stream-processing health metric.
        # Measures how far behind the consumer is from the stream's tip.
        # A healthy consumer has iterator age near 0. Growing iterator age
        # means the consumer cannot keep up with the producer rate.
        cw.Alarm(
            self, "IteratorAgeAlarm",
            alarm_name="Week8-IteratorAge",
            alarm_description="WindowAggregator falling behind the stream - "
                              "iterator age > 60s",
            metric=aggregator_fn.metric(
                metric_name="IteratorAge",
                period=cdk.Duration.minutes(1),
                statistic="Maximum",
            ),
            threshold=60000,    # milliseconds
            evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # Late events queue depth - non-zero means events are arriving
        # after their window has closed
        cw.Alarm(
            self, "LateEventsAlarm",
            alarm_name="Week8-LateEvents",
            alarm_description="Late events queue depth > 5 - "
                              "events arriving after window closed",
            metric=late_queue.metric_approximate_number_of_messages_visible(
                period=cdk.Duration.minutes(1), statistic="Maximum",
            ),
            threshold=5,
            evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # Lambda errors - aggregator
        cw.Alarm(
            self, "AggregatorErrorAlarm",
            alarm_name="Week8-Aggregator-Errors",
            alarm_description="WindowAggregator error rate elevated",
            metric=aggregator_fn.metric_errors(
                period=cdk.Duration.minutes(5), statistic="Sum",
            ),
            threshold=5,
            evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        # -- CloudWatch Dashboard -------------------------------------------
        dashboard = cw.Dashboard(
            self, "StreamDashboard",
            dashboard_name="INFO7375-Week8-StreamProcessing",
        )

        dashboard.add_widgets(
            # Row 1: the most important panel - iterator age
            cw.GraphWidget(
                title="Iterator age (ms) - consumer lag behind stream tip",
                left=[aggregator_fn.metric(
                    metric_name="IteratorAge",
                    period=cdk.Duration.minutes(1), statistic="Maximum",
                )],
                width=12,
            ),
            cw.GraphWidget(
                title="Kinesis incoming records per minute",
                left=[cw.Metric(
                    namespace="AWS/Kinesis", metric_name="IncomingRecords",
                    dimensions_map={"StreamName": clickstream.stream_name},
                    period=cdk.Duration.minutes(1), statistic="Sum",
                )],
                width=12,
            ),
            # Row 2: window aggregation health
            cw.GraphWidget(
                title="WindowAggregator invocations / errors",
                left=[
                    aggregator_fn.metric_invocations(
                        period=cdk.Duration.minutes(1), statistic="Sum", label="invocations"),
                    aggregator_fn.metric_errors(
                        period=cdk.Duration.minutes(1), statistic="Sum", label="errors"),
                ],
                width=12,
            ),
            cw.GraphWidget(
                title="Late events queue depth",
                left=[late_queue.metric_approximate_number_of_messages_visible(
                    period=cdk.Duration.minutes(1), statistic="Maximum",
                )],
                width=12,
            ),
            # Row 3: throughput and latency
            cw.GraphWidget(
                title="WindowAggregator duration p99 (ms)",
                left=[aggregator_fn.metric_duration(
                    period=cdk.Duration.minutes(1), statistic="p99",
                )],
                width=12,
            ),
            cw.GraphWidget(
                title="API Gateway request count",
                left=[cw.Metric(
                    namespace="AWS/ApiGateway", metric_name="Count",
                    dimensions_map={"ApiName": "week8-events-api"},
                    period=cdk.Duration.minutes(1), statistic="Sum",
                )],
                width=12,
            ),
            # Row 4: late data handler
            cw.GraphWidget(
                title="LateDataHandler invocations",
                left=[late_handler_fn.metric_invocations(
                    period=cdk.Duration.minutes(1), statistic="Sum",
                )],
                width=12,
            ),
            cw.GraphWidget(
                title="Late events DLQ depth",
                left=[late_dlq.metric_approximate_number_of_messages_visible(
                    period=cdk.Duration.minutes(1), statistic="Maximum",
                )],
                width=12,
            ),
            cw.GraphWidget(
                title="Discarded stream batches (failure queue depth)",
                left=[stream_failures.metric_approximate_number_of_messages_visible(
                    period=cdk.Duration.minutes(1), statistic="Maximum",
                )],
                width=12,
            ),
        )

        # -- Outputs --------------------------------------------------------
        cdk.CfnOutput(self, "ApiEndpoint",
                      value=api.url,
                      description="Base URL (ends with a slash) - POST /emails, GET /health, and the read API")
        cdk.CfnOutput(self, "ClickstreamName",
                      value=clickstream.stream_name,
                      description="Kinesis stream - 2 shards")
        cdk.CfnOutput(self, "ReplayTarget",
                      value=f"https://{api.rest_api_id}.execute-api.{self.region}.amazonaws.com/{api.deployment_stage.stage_name}",
                      description="The API URL WITHOUT the trailing slash: use it as Artillery's --target (a trailing slash makes a double slash)")
        cdk.CfnOutput(self, "MailTableName",
                      value=mail_table.table_name,
                      description="DynamoDB - delivered mail (inbox and late)")
        cdk.CfnOutput(self, "QuarantineTableName",
                      value=quarantine_table.table_name,
                      description="DynamoDB - quarantined mail: metadata and a reason")
        cdk.CfnOutput(self, "WatermarkTableName",
                      value=watermark_table.table_name,
                      description="DynamoDB - per-shard watermark state")
        cdk.CfnOutput(self, "LateQueueUrl",
                      value=late_queue.queue_url,
                      description="SQS - events arriving after window closed")
        cdk.CfnOutput(self, "LateDlqUrl",
                      value=late_dlq.queue_url,
                      description="SQS DLQ for late events handler")
        cdk.CfnOutput(self, "StreamFailuresQueueUrl",
                      value=stream_failures.queue_url,
                      description="SQS - details of stream batches the consumer discarded")
        cdk.CfnOutput(self, "DashboardUrl",
                      value=f"https://{self.region}.console.aws.amazon.com/cloudwatch/home"
                            f"#dashboards:name=INFO7375-Week8-StreamProcessing",
                      description="CloudWatch dashboard - watch IteratorAge during Break")

        if search:
            self._add_search_index(*search, mail_table=mail_table, reader_fn=reader_fn, alert_topic=alert_topic, dashboard=dashboard)

    def _add_search_index(self, domain_name, domain_region, endpoint, mail_table, reader_fn, alert_topic, dashboard):
        """Everything the search index adds. The domain itself is not created: it exists already, and is only named."""
        index = self.node.try_get_context("search_index") or "week8-mail"
        # An IAM resource for a path inside the domain: .../domain/NAME/PATH. The trailing path is what keeps each Lambda to its own job.
        arn = lambda path: self.format_arn(service="es", region=domain_region, resource="domain", resource_name=f"{domain_name}/{path}",
                                           arn_format=cdk.ArnFormat.SLASH_RESOURCE_NAME)
        search_env = {"OPENSEARCH_URL": endpoint, "OPENSEARCH_REGION": domain_region, "OPENSEARCH_INDEX": index}

        # The stream consumer retries a failing batch a limited number of times and then discards it. This queue keeps the details (metadata, not
        # the records) of every batch the indexer gave up on, so that a human can look: the index is behind the table until the reindex runs.
        index_failures = sqs.Queue(self, "IndexFailuresQueue", queue_name="week8-index-failures", retention_period=cdk.Duration.days(14))

        indexer_fn = lambda_.Function(
            self, "Indexer",
            function_name="week8-indexer",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/indexer"),
            timeout=cdk.Duration.seconds(60),
            memory_size=256,
            environment={**search_env, "LOG_LEVEL": "INFO"},
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        indexer_fn.add_event_source(
            lambda_events.DynamoEventSource(
                mail_table,
                # The stream is new, so nothing older exists; TRIM_HORIZON also means nothing is missed between the stream and this mapping starting.
                starting_position=lambda_.StartingPosition.TRIM_HORIZON,
                batch_size=100,
                # A short window: the index should trail the table by seconds (the delivery Lambda's own window is 10 s). A tunable, not a law.
                max_batching_window=cdk.Duration.seconds(2),
                # The indexer reports WHICH records failed, so only those are retried.
                report_batch_item_failures=True,
                # Never retry forever (the default): a batch that cannot be indexed would hold up its shard. Bounded retries and a bounded age, then the
                # failure queue. bisect splits a failing batch to isolate the bad record.
                retry_attempts=3,
                max_record_age=cdk.Duration.hours(6),
                bisect_batch_on_error=True,
                on_failure=lambda_events.SqsDlq(index_failures),
            )
        )
        indexer_fn.add_to_role_policy(iam.PolicyStatement(actions=["es:ESHttpPost"], resources=[arn("_bulk")]))        # the bulk writes
        indexer_fn.add_to_role_policy(iam.PolicyStatement(actions=["es:ESHttpPut"], resources=[arn(index)]))            # creating the index

        # The reader may only SEARCH this index: a POST to .../INDEX/_search, nothing else (it cannot write, read other indexes, or delete).
        for name, value in search_env.items():
            reader_fn.add_environment(name, value)
        reader_fn.add_to_role_policy(iam.PolicyStatement(actions=["es:ESHttpPost"], resources=[arn(f"{index}/_search")]))

        cw.Alarm(
            self, "IndexerIteratorAgeAlarm",
            alarm_name="Week8-Indexer-IteratorAge",
            alarm_description="The search index is falling behind the mail table - iterator age > 60s",
            metric=indexer_fn.metric(metric_name="IteratorAge", period=cdk.Duration.minutes(1), statistic="Maximum"),
            threshold=60000, evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))
        cw.Alarm(
            self, "IndexerErrorAlarm",
            alarm_name="Week8-Indexer-Errors",
            alarm_description="Indexer error rate elevated - the search domain may be down or refusing requests",
            metric=indexer_fn.metric_errors(period=cdk.Duration.minutes(5), statistic="Sum"),
            threshold=5, evaluation_periods=2,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))
        cw.Alarm(
            self, "IndexFailuresAlarm",
            alarm_name="Week8-Index-Failures",
            alarm_description="The indexer gave up on a batch: the index is missing mail the table has (run scripts/reindex.py)",
            metric=index_failures.metric_approximate_number_of_messages_visible(period=cdk.Duration.minutes(1), statistic="Maximum"),
            threshold=0, evaluation_periods=1,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
        ).add_alarm_action(cw_actions.SnsAction(alert_topic))

        dashboard.add_widgets(
            cw.GraphWidget(title="Indexer iterator age (ms) - how far the index trails the table",
                           left=[indexer_fn.metric(metric_name="IteratorAge", period=cdk.Duration.minutes(1), statistic="Maximum")], width=12),
            cw.GraphWidget(title="Indexer invocations / errors",
                           left=[indexer_fn.metric_invocations(period=cdk.Duration.minutes(1), statistic="Sum", label="invocations"),
                                 indexer_fn.metric_errors(period=cdk.Duration.minutes(1), statistic="Sum", label="errors")], width=12),
            cw.GraphWidget(title="Index failures (batches the indexer gave up on)",
                           left=[index_failures.metric_approximate_number_of_messages_visible(period=cdk.Duration.minutes(1), statistic="Maximum")], width=12),
        )

        cdk.CfnOutput(self, "SearchEndpoint", value=endpoint, description="The OpenSearch domain the index lives in (not created by this stack)")
        cdk.CfnOutput(self, "SearchIndex", value=index, description="The index the Indexer writes and the Reader searches")
        cdk.CfnOutput(self, "IndexFailuresQueueUrl", value=index_failures.queue_url,
                      description="SQS - details of stream batches the indexer discarded (any message here means: run scripts/reindex.py)")
