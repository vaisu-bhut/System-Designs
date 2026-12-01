#!/usr/bin/env python3
import aws_cdk as cdk
from stack import EmailSearchStack

app = cdk.App()

EmailSearchStack(
    app,
    "Week9EmailSearchStack",
    env=cdk.Environment(
        account=app.node.try_get_context("account"),
        region=app.node.try_get_context("region") or "us-east-1",
    ),
    description="INFO7375 Week 9 - AWS Email Server with OpenSearch Search, Recommendations & UI",
)

app.synth()
