#!/usr/bin/env python3
import aws_cdk as cdk
from stack import Week7CdnEdgeStack

app = cdk.App()

# This entire course runs out of a single account/region
# (112764516604, us-east-1) which happens to simplify Lambda@Edge this
# week - Lambda@Edge functions MUST be created in us-east-1, and since
# the stack already deploys there, no cross-region companion stack is
# needed (contrast with aws_cloudfront.experimental.EdgeFunction, which
# exists specifically to handle the case where your main stack is NOT
# in us-east-1 - not needed here).
Week7CdnEdgeStack(
    app,
    "Week7CdnEdgeStack",
    env=cdk.Environment(account="112764516604", region="us-east-1"),
)

app.synth()
