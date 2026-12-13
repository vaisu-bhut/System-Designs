"""The chat UI (services/ui): the markdown renderer's own tests (run in Node)
and static checks that keep the page safe under its Content-Security-Policy."""
import os
import re
import shutil
import subprocess

import pytest

from config import UI_CONTENT_SECURITY_POLICY
from conftest import ROOT

UI = os.path.join(ROOT, "services", "ui")
NODE = shutil.which("node")


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_markdown_renderer_passes_its_node_tests():
    r = subprocess.run([NODE, "--test", os.path.join(ROOT, "tests", "ui", "markdown.test.js")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def test_page_is_self_contained_and_needs_no_inline_code():
    html = read(UI, "index.html")
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.S)
    assert scripts and all('src="' in attrs and not body.strip() for attrs, body in scripts)
    assert not re.search(r"""(?:src|href)=["'](?:https?:)?//""", html), "loads something from another origin"
    assert not re.search(r"\son[a-z]+\s*=", html), "inline event handler (the CSP blocks it)"
    assert not re.search(r"\sstyle\s*=", html), "inline style attribute (the CSP blocks it)"
    assert "<style" not in html
    for asset in re.findall(r'(?:src|href)="([^"#/][^"#]*)"', html):     # relative: files of the UI
        assert os.path.exists(os.path.join(UI, asset)), "missing asset " + asset


def test_meta_policy_equals_the_header_policy():
    html = read(UI, "index.html")
    meta = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html).group(1)
    # frame-ancestors is ignored in a meta tag, so only the header carries it
    assert meta == UI_CONTENT_SECURITY_POLICY.replace("; frame-ancestors 'none'", "")


def test_scripts_never_evaluate_strings_or_set_inline_styles():
    for name in ("app.js", "markdown.js", "boot.js"):
        src = read(UI, name)
        assert not re.search(r"\beval\(|new Function|set(?:Timeout|Interval)\(\s*['\"`]", src), name
        assert not re.search(r"""setAttribute\(\s*["']style|\bstyle:\s|cssText""", src), name


def test_html_is_only_injected_from_trusted_sources():
    # Model output must reach the page through Markdown.render (escapes all
    # input) or textContent. Every innerHTML assignment is on this list.
    src = read(UI, "app.js")
    allowed = (r"svg\(", r"md\(", r"""'<svg viewBox="0 0 32 32">""")
    sinks = re.findall(r"innerHTML\s*=\s*([^;]+);", src)
    assert sinks
    for rhs in sinks:
        assert any(re.match(a, rhs.strip()) for a in allowed), "unexpected innerHTML source: " + rhs
    assert "insertAdjacentHTML" not in src and "outerHTML" not in src and "document.write" not in src


def test_ui_calls_only_routes_the_gateway_serves():
    src = read(UI, "app.js")
    gateway = read(ROOT, "services", "gateway", "main.py")
    paths = set(re.findall(r'"(/v1/[a-z]+)"', src))
    assert {"/v1/chat", "/v1/status", "/v1/conversations", "/v1/memory"} <= paths
    for path in paths:
        assert '"{}'.format(path) in gateway, path
