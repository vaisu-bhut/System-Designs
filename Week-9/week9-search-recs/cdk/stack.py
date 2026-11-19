"""
INFO7375 Week 9 - the search domain (one small Amazon OpenSearch Service domain for the lab)

Topology:
  your Mac (scripts/ with signed requests) --HTTPS--> OpenSearch domain "week9-search" (one node, public endpoint, IAM access only)

No Lambdas and no API Gateway: in this module the scripts talk to the cluster directly.

KEY DESIGN DECISIONS (and what each one costs or risks):
  - ONE data node, t3.small.search, 10 GiB gp3. Cheap (about four cents an hour, a secondary-source figure) and enough for the lab. The lecture
    quotes the limits that come with it: AWS does not recommend T3 for production, T3 cannot be used with standby, and the largest HTTP request
    the domain accepts is 10 MiB.
  - Engine version OpenSearch 3.7. AWS offers 3.6 and 3.7 as of July 2026; the Docker container used in class is 3.9.0. Say the gap aloud.
  - ACCESS IS IAM ONLY. The resource policy admits principals of THIS account (the account root principal), and the caller must still be allowed es:ESHttp* by its own identity
    policy (an administrator is). Requests must be SIGNED (SigV4); an unsigned request is refused with HTTP 403. There is no password and no fine-grained
    access control, so there is NO OpenSearch Dashboards login in this version (a browser cannot sign requests).
  - HTTPS enforced with TLS 1.2, node-to-node encryption on, encryption at rest on.
  - The removal policy is DESTROY ON PURPOSE. The construct's default is RETAIN: with the default, `cdk destroy` would leave the domain running and
    billing. tests/test_cdk_stack.py fails if this ever changes.
  - Every setting that has a risky default is set explicitly: capacity (the default is a much larger r5.large.search node), TLS policy (the default is
    TLS 1.0), HTTPS (not enforced by default), standby (not allowed with T3).
  - A domain cannot be stopped, only deleted. Create it shortly before use and destroy it afterwards (AWS_RUNBOOK.md ends with the teardown).
"""
import aws_cdk as cdk
from aws_cdk import (
    aws_ec2 as ec2,
    aws_opensearchservice as opensearch,
)
from constructs import Construct

DOMAIN_NAME = "week9-search"          # 3 to 28 characters, lowercase letters, digits and hyphens, starting with a letter


class SearchDomainStack(cdk.Stack):
    def __init__(self, scope: Construct, id: str, **kwargs):
        super().__init__(scope, id, **kwargs)

        # The ARN is written out by hand: using domain.domain_arn inside the domain's own access policy would be a circular reference.
        domain_resources = f"arn:aws:es:{self.region}:{self.account}:domain/{DOMAIN_NAME}/*"

        domain = opensearch.Domain(
            self, "SearchDomain",
            domain_name=DOMAIN_NAME,
            version=opensearch.EngineVersion.OPENSEARCH_3_7,
            capacity=opensearch.CapacityConfig(
                data_nodes=1,
                data_node_instance_type="t3.small.search",
                multi_az_with_standby_enabled=False,        # T3 instance types cannot be used with standby
            ),
            ebs=opensearch.EbsOptions(enabled=True, volume_size=10, volume_type=ec2.EbsDeviceVolumeType.GP3),
            zone_awareness=opensearch.ZoneAwarenessConfig(enabled=False),
            enforce_https=True,
            tls_security_policy=opensearch.TLSSecurityPolicy.TLS_1_2,
            node_to_node_encryption=True,
            encryption_at_rest=opensearch.EncryptionAtRestOptions(enabled=True),
            removal_policy=cdk.RemovalPolicy.DESTROY,       # the default is RETAIN: see the docstring
        )

        # The access policy is set as a PROPERTY of the domain, at creation. The high-level access_policies argument would instead add a custom
        # resource with its own helper Lambda, role and IAM policy that changes the domain AFTER it exists (a second, slow configuration change on
        # a live domain, and one more thing that can fail). tests/test_cdk_stack.py checks that the stack stays a single resource.
        domain.node.default_child.add_property_override("AccessPolicies", {
            "Version": "2012-10-17",
            "Statement": [{
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{self.account}:root"},
                "Action": "es:ESHttp*",
                "Resource": domain_resources,
            }],
        })

        cdk.Tags.of(self).add("course", "INFO7375")
        cdk.Tags.of(self).add("project", "week9-search")

        cdk.CfnOutput(self, "DomainName", value=DOMAIN_NAME)
        cdk.CfnOutput(self, "DomainEndpoint", value=domain.domain_endpoint, description="host name only")
        cdk.CfnOutput(self, "DomainUrl", value=f"https://{domain.domain_endpoint}", description="export this as OPENSEARCH_URL")
