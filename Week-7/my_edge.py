"""
my_edge.py - Lambda@Edge Viewer-Request Handlers
Completed for Week 7 Edge in a Box Lab
Author: Rutuja
"""
from urllib.parse import parse_qsl, urlencode


def block_admin(event, context=None):
    """Task A: Block /admin/ at the edge with HTTP 403 Forbidden."""
    request = event["Records"][0]["cf"]["request"]
    if request.get("uri", "").startswith("/admin/"):
        return {
            "status": "403",
            "statusDescription": "Forbidden",
            "headers": {
                "content-type": [{"key": "Content-Type", "value": "application/json"}]
            },
            "body": '{"detail": "forbidden"}',
        }
    return request


def normalize_query(event, context=None):
    """Task B: Normalize cache keys by sorting parameters and dropping utm_* tracking labels."""
    request = event["Records"][0]["cf"]["request"]
    raw_qs = request.get("querystring", "")
    if raw_qs:
        # parse_qsl handles lenient edge cases (a, a=1=2, democrats=1;republicans=0) safely
        pairs = parse_qsl(raw_qs, keep_blank_values=True)
        filtered = sorted([(k, v) for k, v in pairs if not k.lower().startswith("utm_")])
        request["querystring"] = urlencode(filtered)
    return request


def redirect_old(event, context=None):
    """Task C: Redirect /old-products to /products with HTTP 301 Moved Permanently."""
    request = event["Records"][0]["cf"]["request"]
    if request.get("uri", "") == "/old-products":
        return {
            "status": "301",
            "statusDescription": "Moved Permanently",
            "headers": {
                "location": [{"key": "Location", "value": "/products"}]
            },
            "body": "",
        }
    return request

