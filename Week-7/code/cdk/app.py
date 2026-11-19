#!/usr/bin/env python3
import os
import aws_cdk as cdk
from stack import Week7CdnEdgeStack

app = cdk.App()

account = (
    app.node.try_get_context("account")
    or os.environ.get("CDK_DEFAULT_ACCOUNT")
    or "189541947550"
)
region = (
    app.node.try_get_context("region")
    or os.environ.get("CDK_DEFAULT_REGION")
    or "us-east-1"
)

Week7CdnEdgeStack(
    app,
    "Week7CdnEdgeStack",
    env=cdk.Environment(account=account, region=region),
)

app.synth()
