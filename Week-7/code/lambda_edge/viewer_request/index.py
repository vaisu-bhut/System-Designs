"""
Lambda@Edge - viewer-request trigger.

Fires at the edge location closest to the viewer, BEFORE CloudFront
checks its cache. This is the earliest point in the request lifecycle
where custom code can run.

What this function does (deliberately small - Lambda@Edge viewer-request
functions run on every single request, cached or not, so cost and
latency budget matter a lot more here than in a regular Lambda):

  1. Reads the CloudFront-Viewer-Country header (auto-populated by
     CloudFront when geo-detection is enabled) and copies it into a
     custom header, X-Client-Region, that CatalogService could use to
     localize pricing/currency in a future extension.
  2. Adds a normalized cache-key-relevant query parameter is NOT done
     here on purpose - viewer-request is the wrong place to change the
     cache key without also updating the CloudFront cache policy, and
     that mismatch is a common real-world bug. This function only adds
     headers CatalogService can read; it does not alter what CloudFront
     treats as the cache key.

Restrictions that shaped this code (Lambda@Edge, not regular Lambda):
  - No environment variables (not supported for Lambda@Edge on
    viewer-request/viewer-response triggers). Anything this function
    needs must be a literal or come from the event.
  - Execution time budget for viewer-request/viewer-response is 5
    seconds max, 128 MB max memory. Keep this function trivial.
  - Must be deployed to us-east-1 and referenced by a published
    version ARN (not $LATEST) in the CloudFront distribution config.

Scenario D (Lambda@Edge cold start) targets THIS function: a fresh
version publish invalidates warm execution environments at edge
locations, so the first request after a deploy pays a cold start
penalty that shows up as a p99 latency spike in the CloudFront
Lambda@Edge CloudWatch metrics (these metrics only appear in
us-east-1 regardless of which edge location served the request).
"""


def handler(event, context):
    request = event["Records"][0]["cf"]["request"]
    headers = request["headers"]

    viewer_country = "unknown"
    if "cloudfront-viewer-country" in headers:
        viewer_country = headers["cloudfront-viewer-country"][0]["value"]

    headers["x-client-region"] = [
        {"key": "X-Client-Region", "value": viewer_country}
    ]

    return request
