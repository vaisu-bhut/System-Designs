"""MailGate: the reusable gate. Cognito tokens with two scopes, and an optional stricter throttle on one route.

What it creates (always, so that you can fetch tokens at any time):
  * a Cognito user pool, used only as the home of the identity provider (there are no human users);
  * a RESOURCE SERVER called "mail" with two scopes, mail/read and mail/write;
  * a domain, which is where the token endpoint lives;
  * two app clients for MACHINES (OAuth "client credentials"): a writer that may ask for mail/write only,
    and a reader that may ask for mail/read only.
What changes with the switches:
  * protect=True  -> method_options("read") and method_options("write") return a Cognito authorizer plus the scope the route needs;
  * throttle=True -> throttle_options() returns a stricter throttle for GET /search.
To protect another API (the Week 8 server, after Thanksgiving) you create a MailGate and add **gate.method_options("read") to each add_method.
"""
import aws_cdk as cdk
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_cognito as cognito
from constructs import Construct

SEARCH_RATE, SEARCH_BURST = 2, 4         # the throttle on GET /search: 2 requests a second, bursts of 4


class MailGate(Construct):
    def __init__(self, scope: Construct, construct_id: str, *, protect: bool = False, throttle: bool = False):
        super().__init__(scope, construct_id)
        self.protect, self.throttle = protect, throttle

        self.pool = cognito.UserPool(
            self, "Pool",
            user_pool_name="week10-gate",
            self_sign_up_enabled=False,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        read = cognito.ResourceServerScope(scope_name="read", scope_description="Read and search mail")
        write = cognito.ResourceServerScope(scope_name="write", scope_description="Send mail")
        self.resource_server = self.pool.add_resource_server("MailServer", identifier="mail", scopes=[read, write])

        # The token endpoint lives under this domain. The account id keeps the prefix unique in the Region.
        self.domain = self.pool.add_domain(
            "Domain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=f"week10-gate-{cdk.Aws.ACCOUNT_ID}"),
        )

        def machine_client(client_id: str, name: str, scope: cognito.ResourceServerScope):
            return self.pool.add_client(
                client_id,
                user_pool_client_name=name,
                generate_secret=True,
                o_auth=cognito.OAuthSettings(
                    flows=cognito.OAuthFlows(client_credentials=True),
                    scopes=[cognito.OAuthScope.resource_server(self.resource_server, scope)],
                ),
            )
        self.writer_client = machine_client("WriterClient", "week10-writer", write)
        self.reader_client = machine_client("ReaderClient", "week10-reader", read)

        self.authorizer = None
        if protect:
            self.authorizer = apigw.CognitoUserPoolsAuthorizer(
                self, "Authorizer", authorizer_name="week10-gate", cognito_user_pools=[self.pool],
            )

    @property
    def token_endpoint(self) -> str:
        return f"{self.domain.base_url()}/oauth2/token"

    def method_options(self, scope_name: str) -> dict:
        """Keyword arguments for add_method: nothing when open, a Cognito authorizer and the scope when protected."""
        if not self.protect:
            return {}
        return dict(
            authorization_type=apigw.AuthorizationType.COGNITO,
            authorizer=self.authorizer,
            authorization_scopes=[f"mail/{scope_name}"],
        )

    def throttle_options(self) -> dict:
        """Method-level throttles to merge into the stage's method_options: only GET /search, and only when throttle is on."""
        if not self.throttle:
            return {}
        return {"/search/GET": apigw.MethodDeploymentOptions(throttling_rate_limit=SEARCH_RATE, throttling_burst_limit=SEARCH_BURST)}
