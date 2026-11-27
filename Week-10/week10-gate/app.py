#!/usr/bin/env python3
"""The Week 10 gate demo: a small mail server and the gate in front of it.

    cdk deploy                                   the server, OPEN (nobody is asked for anything)
    cdk deploy -c protect=true                   + Cognito tokens: 401 without a token, 403 without the right scope
    cdk deploy -c protect=true -c throttle=true  + a stricter throttle on GET /search: 429 when it is called too fast
    cdk deploy -c search=true ...                + every message is also indexed in OpenSearch (the Week 9 domain) and /search asks it
    (-c search_domain=NAME -c search_endpoint=https://... point it at another domain)
"""
import aws_cdk as cdk
from stack import DEFAULT_SEARCH_DOMAIN, DEFAULT_SEARCH_ENDPOINT, MailGateDemoStack


def flag(app, name):
    """A context switch: -c name=true turns it on; anything else (or nothing) leaves it off."""
    return str(app.node.try_get_context(name)).lower() in ("true", "1", "yes")


app = cdk.App()
MailGateDemoStack(
    app,
    "Week10GateStack",
    protect=flag(app, "protect"),
    throttle=flag(app, "throttle"),
    search=flag(app, "search"),
    search_domain=app.node.try_get_context("search_domain") or DEFAULT_SEARCH_DOMAIN,
    search_endpoint=app.node.try_get_context("search_endpoint") or DEFAULT_SEARCH_ENDPOINT,
    env=cdk.Environment(
        account=app.node.try_get_context("account"),
        region=app.node.try_get_context("region") or "us-east-1",
    ),
    description="INFO7375 Week 10 - a small mail server and the gate in front of it",
)
app.synth()
