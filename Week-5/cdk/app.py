#!/usr/bin/env python3
import os
import aws_cdk as cdk
from stack import EventDrivenStack

app = cdk.App()

EventDrivenStack(
    app,
    "Week5EventDrivenStack",
    # Hardcoded, matching every other week's stack - relying on
    # `-c account=...` at deploy time is easy to forget and produces a
    # confusing environment-agnostic synth rather than a clear error.
    #env=cdk.Environment(account="11276451...", region="us-east-1"),
    
    # Auto-discovered, not hardcoded - this artifact is distributed to
    # students, each deploying to their own AWS account. CDK_DEFAULT_ACCOUNT/
    # CDK_DEFAULT_REGION are set automatically by the cdk CLI from whatever
    # AWS credentials are currently active (same info `aws sts
    # get-caller-identity` returns) - every student already has this
    # available from configuring the CLI for prior weeks' deploys.
    # try_get_context() checked first, so an explicit `-c account=...`
    # still overrides this if you ever need to target a specific account, like so:
    # cdk deploy -c account=11276451... -c region=us-east-1
    env=cdk.Environment(
        account=app.node.try_get_context("account") or os.environ.get("CDK_DEFAULT_ACCOUNT"),
        region=app.node.try_get_context("region") or os.environ.get("CDK_DEFAULT_REGION", "us-east-1"),
    ),
    description="Info7375 Week 5 - Event-Driven Architecture Lab",
)

app.synth()
