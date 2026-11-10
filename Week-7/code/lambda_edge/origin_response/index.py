"""
Lambda@Edge - origin-response trigger.

Fires after CloudFront receives a response from the origin (ALB or the
S3 fallback), before that response is cached and returned to the
viewer. This is the function students will point to when they diagnose
Scenario A (cache poisoning).

What this function does:
  - Adds an X-Processed-At-Edge header so students can tell, from a plain
    curl -I, whether a response passed through this function (useful
    when comparing a direct-to-ALB request against a through-CloudFront
    request during Break scenarios).
  - Enforces a HARD CEILING on Cache-Control max-age for the /products
    path. This exists so the class can run Scenario A twice: once with
    this safety net DISABLED (env-var style toggle via the
    ENFORCE_MAX_AGE_CEILING constant below, since Lambda@Edge does not
    support environment variables, so this is a code constant, not a
    config value) to reproduce the incident, and once with it ENABLED
    to show the fix. Changing this constant requires publishing a new
    version and updating the distribution - which is itself part of
    the lesson: edge fixes are a deploy, not a hot config flip.

Restrictions:
  - Same 5 second / 128 MB budget as viewer-request.
  - origin-response CAN read and modify the response body, but this
    function does not, to stay inside the "keep it trivial" execution
    budget - CatalogService already returns response bodies unchanged.
"""

# Lambda@Edge functions cannot use environment variables on
# viewer-request/response OR origin-request/response triggers as of
# this writing for anything that needs to differ per-stage without a
# redeploy - this is a literal by design, see module docstring.
# ~dk start with False, because the fix is to make it True!
ENFORCE_MAX_AGE_CEILING = False
MAX_AGE_CEILING_SECONDS = 60


def handler(event, context):
    response = event["Records"][0]["cf"]["response"]
    headers = response["headers"]

    headers["x-processed-at-edge"] = [
        {"key": "X-Processed-At-Edge", "value": "true"}
    ]

    if ENFORCE_MAX_AGE_CEILING and "cache-control" in headers:
        current_value = headers["cache-control"][0]["value"]
        if "max-age=" in current_value:
            try:
                prefix, rest = current_value.split("max-age=", 1)
                digits = ""
                for ch in rest:
                    if ch.isdigit():
                        digits += ch
                    else:
                        break
                origin_max_age = int(digits) if digits else 0
                if origin_max_age > MAX_AGE_CEILING_SECONDS:
                    suffix = rest[len(digits):]
                    headers["cache-control"][0]["value"] = "{}max-age={}{}".format(
                        prefix, MAX_AGE_CEILING_SECONDS, suffix
                    )
                    headers["x-max-age-clamped"] = [
                        {"key": "X-Max-Age-Clamped", "value": "true"}
                    ]
            except (ValueError, IndexError):
                # If the header is malformed, leave it alone rather than
                # risk breaking the response - fail open on parsing,
                # but this is exactly the kind of silent edge case
                # worth raising in the Defend phase.
                pass

    return response
