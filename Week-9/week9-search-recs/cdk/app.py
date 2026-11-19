#!/usr/bin/env python3
import aws_cdk as cdk
from stack import SearchDomainStack

app = cdk.App()

SearchDomainStack(
    app,
    "Week9SearchStack",
    env=cdk.Environment(
        account=app.node.try_get_context("account"),
        region=app.node.try_get_context("region") or "us-east-1",
    ),
    description="INFO7375 Week 9 - Search and Recommendations Lab (one small OpenSearch domain)",
)

app.synth()
