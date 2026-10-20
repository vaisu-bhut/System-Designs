#!/usr/bin/env python3
import aws_cdk as cdk
from stack import DataStorageStack

app = cdk.App()

DataStorageStack(
    app,
    "Week6DataStorageStack",
    env=cdk.Environment(
        account=app.node.try_get_context("account"),
        region=app.node.try_get_context("region") or "us-east-1",
    ),
    description="INFO7375 Week 6 - Data Storage Patterns Lab",
)

app.synth()
