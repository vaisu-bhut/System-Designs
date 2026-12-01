"""A small mail server and the gate in front of it.

Routes:   POST /emails   send a message into a mailbox        (needs mail/write when protected)
          GET  /search   find messages in one mailbox         (needs mail/read when protected)
          GET  /health   is it up                             (always open: some doors stay open on purpose)
One DynamoDB table (partition key: mailbox, sort key: id) and one Lambda behind both mail routes.

With search=True the Lambda ALSO indexes every message into an OpenSearch domain that already exists (the Week 9 domain, by default) and
GET /search asks OpenSearch. The domain is not created or deleted here: this stack only gets permission to call it, with signed requests.
"""
import os

import aws_cdk as cdk
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

from mail_gate import MailGate

HERE = os.path.dirname(os.path.abspath(__file__))

# The Week 9 domain (the endpoint was printed by the Week 9 deploy; `aws opensearch describe-domain --domain-name week9-search` shows it again).
DEFAULT_SEARCH_DOMAIN = "week9-search"
DEFAULT_SEARCH_ENDPOINT = "https://search-week9-search-icigcvmmkvc7kjqxiwbxttdc2m.us-east-1.es.amazonaws.com"
SEARCH_INDEX = "gate-emails"           # a NEW index: the Week 9 index (emails) is left alone


class MailGateDemoStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, protect: bool = False, throttle: bool = False, search: bool = False,
                 search_domain: str = DEFAULT_SEARCH_DOMAIN, search_endpoint: str = DEFAULT_SEARCH_ENDPOINT, **kwargs):
        super().__init__(scope, construct_id, **kwargs)

        gate = MailGate(self, "Gate", protect=protect, throttle=throttle)

        table = dynamodb.Table(
            self, "MailTable",
            partition_key=dynamodb.Attribute(name="mailbox", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        fn = lambda_.Function(
            self, "MailFunction",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=lambda_.Code.from_asset(os.path.join(HERE, "handler")),
            timeout=cdk.Duration.seconds(20 if search else 10),
            memory_size=512,                 # CPU grows with memory: a cold start with boto3 at 128 MB was seconds long
            environment={"TABLE_NAME": table.table_name, **({"SEARCH_ENDPOINT": search_endpoint, "SEARCH_INDEX": SEARCH_INDEX} if search else {})},
            log_group=logs.LogGroup(self, "MailLogs", retention=logs.RetentionDays.ONE_WEEK, removal_policy=cdk.RemovalPolicy.DESTROY),
        )
        table.grant_read_write_data(fn)
        if search:
            # The domain admits principals of this account, but the caller must ALSO be allowed by its own identity: this is that permission.
            fn.add_to_role_policy(iam.PolicyStatement(
                actions=["es:ESHttpGet", "es:ESHttpHead", "es:ESHttpPost", "es:ESHttpPut"],
                resources=[f"arn:aws:es:{self.region}:{self.account}:domain/{search_domain}/*"],
            ))

        api = apigw.RestApi(
            self, "MailApi",
            rest_api_name="week10-gate-api",
            description="INFO7375 Week 10 - a small mail server behind a gate",
            cloud_watch_role=False,                  # do not touch the ACCOUNT-WIDE API Gateway logging role: it outlives this stack
            deploy_options=apigw.StageOptions(
                stage_name="prod",
                throttling_rate_limit=1000,        # the same stage default as the Week 8 server
                throttling_burst_limit=2000,
                metrics_enabled=True,
                method_options=gate.throttle_options(),
            ),
        )
        integration = apigw.LambdaIntegration(fn, proxy=True)
        api.root.add_resource("emails").add_method("POST", integration, **gate.method_options("write"))
        api.root.add_resource("search").add_method("GET", integration, **gate.method_options("read"))
        api.root.add_resource("health").add_method(
            "GET",
            apigw.MockIntegration(
                integration_responses=[apigw.IntegrationResponse(
                    status_code="200", response_templates={"application/json": '{"status":"ok"}'})],
                request_templates={"application/json": '{"statusCode":200}'},
            ),
            method_responses=[apigw.MethodResponse(status_code="200")],
        )

        cdk.CfnOutput(self, "ApiEndpoint", value=api.url, description="Base URL of the API (ends with a slash)")
        cdk.CfnOutput(self, "TokenEndpoint", value=gate.token_endpoint, description="Where a machine trades its id and secret for a token")
        cdk.CfnOutput(self, "UserPoolId", value=gate.pool.user_pool_id)
        cdk.CfnOutput(self, "WriterClientId", value=gate.writer_client.user_pool_client_id, description="May ask for mail/write only")
        cdk.CfnOutput(self, "ReaderClientId", value=gate.reader_client.user_pool_client_id, description="May ask for mail/read only")
        cdk.CfnOutput(self, "TableName", value=table.table_name)
        cdk.CfnOutput(self, "SearchBackend", value=f"opensearch {search_endpoint} index {SEARCH_INDEX}" if search else "dynamodb", description="What answers GET /search")
