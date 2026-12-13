// Tests for services/ui/markdown.js, the renderer for untrusted model output.
// Run: node --test tests/ui/markdown.test.js   (tests/test_ui.py runs it under pytest too)
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const Markdown = require(path.join(__dirname, "..", "..", "services", "ui", "markdown.js"));
const render = Markdown.render;
const flat = (html) => html.replace(/\n/g, "");

// --------------------------------------------------------------------------
// Safety: nothing in the input becomes markup, script or a dangerous link
// --------------------------------------------------------------------------
// Every "<" in the output is a real tag (text is escaped to &lt;), so these
// checks look only at the tags the renderer wrote.
const NO_ACTIVE = /<(?!\/?(?:p|br|strong|em|del|code|pre|a|h[1-6]|ul|ol|li|blockquote|hr|table|thead|tbody|tr|th|td|div|span|button|sup|sub|b|i)[\s>])/i;

function assertInert(html, input) {
  assert.ok(!NO_ACTIVE.test(html), "unexpected tag in: " + html + "\nfrom: " + input);
  assert.ok(!/<[^>]*\son[a-z]+\s*=/i.test(html), "event handler attribute in: " + html);
  assert.ok(!/href\s*=\s*"(?!https?:|mailto:)/i.test(html), "unsafe href in: " + html);
}

const ATTACKS = [
  "<script>alert(1)</script>",
  "<img src=x onerror=alert(1)>",
  "<svg onload=alert(1)>",
  "<iframe src=javascript:alert(1)>",
  "<a href=\"javascript:alert(1)\">x</a>",
  "[click](javascript:alert(1))",
  "[click](JaVaScRiPt:alert(1))",
  "[click]( javascript:alert(1) )",
  "[click](data:text/html,<script>alert(1)</script>)",
  "[click](vbscript:msgbox(1))",
  "[click](&#106;avascript:alert(1))",
  "[x](https://e.com/\"onmouseover=\"alert(1))",
  "[x](https://e.com \"title\" onmouseover=alert(1))",
  "![img](javascript:alert(1))",
  "![img](https://e.com/x.png\" onerror=\"alert(1))",
  "<https://e.com\" onmouseover=\"alert(1)>",
  "https://e.com/\"><script>alert(1)</script>",
  "```\" onmouseover=\"alert(1)\ncode\n```",
  "```<script>\nx\n```",
  "| <b onclick=x>a</b> | b |\n|---|---|\n| <img src=x> | 2 |",
  "$<img src=x onerror=alert(1)>$",
  "$$\\frac{<script>}{x}$$",
  "\\(<svg onload=alert(1)>\\)",
  "- <img src=x onerror=alert(1)>\n  - <script>x</script>",
  "> <iframe>\n> > <object>",
  "`<script>` and ``<img src=x>``",
  "**<img src=x onerror=alert(1)>**",
  "\u00000\u0000<script>",
  "<!-- comment --><style>body{}</style>",
  "<math><mi xlink:href=javascript:alert(1)>x</mi></math>",
];

test("raw HTML and dangerous links never become live markup", () => {
  for (const input of ATTACKS) assertInert(render(input), input);
});

test("raw HTML is shown as text", () => {
  assert.equal(render("<b>hi</b>"), "<p>&lt;b&gt;hi&lt;/b&gt;</p>");
});

test("javascript:, data: and vbscript: links keep only their text", () => {
  for (const url of ["javascript:alert(1)", "data:text/html,x", "vbscript:x", "&#106;avascript:alert(1)"]) {
    const html = render("[click](" + url + ")");
    assert.ok(!/<a /.test(html), url + " -> " + html);
    assert.match(html, /click/);
  }
});

test("safe links open in a new tab without referrer or opener", () => {
  assert.equal(render("[docs](https://example.com/a?b=1&c=2)"),
    '<p><a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer nofollow">docs</a></p>');
  assert.match(render("[mail](mailto:a@b.c)"), /href="mailto:a@b.c"/);
});

test("bare URLs are linked without the trailing punctuation", () => {
  assert.equal(render("See https://example.com/path."),
    '<p>See <a href="https://example.com/path" target="_blank" rel="noopener noreferrer nofollow">https://example.com/path</a>.</p>');
  assert.match(render("(see https://en.wikipedia.org/wiki/Queue_(abstract_data_type))"),
    /href="https:\/\/en\.wikipedia\.org\/wiki\/Queue_\(abstract_data_type\)"/);
});

test("images are never loaded", () => {
  const html = render("![a cat](https://example.com/cat.png)");
  assert.ok(!/<img/i.test(html));
  assert.match(html, /<a href="https:\/\/example\.com\/cat\.png"[^>]*>\[image\] a cat<\/a>/);
});

test("the input cannot smuggle placeholder markers", () => {
  const html = render("\u00000\u0000 and `x` and \u00001\u0000");
  assert.ok(!html.includes("\u0000"));
  assert.match(html, /<code>x<\/code>/);
});

// --------------------------------------------------------------------------
// Formatting
// --------------------------------------------------------------------------
test("inline formatting", () => {
  assert.equal(render("**bold**, *it*, _it_, `co<de>`, ~~gone~~"),
    "<p><strong>bold</strong>, <em>it</em>, <em>it</em>, <code>co&lt;de&gt;</code>, <del>gone</del></p>");
});

test("snake_case and 2*3*4 stay as written", () => {
  assert.equal(render("use snake_case_names and 2*3*4"), "<p>use snake_case_names and 2*3*4</p>");
});

test("backslash escapes", () => {
  assert.equal(render("\\*not italic\\* and \\`not code\\`"), "<p>*not italic* and `not code`</p>");
});

test("single newlines are kept as line breaks", () => {
  assert.equal(render("line one\nline two\n\nnew paragraph"), "<p>line one<br>line two</p>\n<p>new paragraph</p>");
});

test("headings, rules and quotes", () => {
  assert.equal(flat(render("# Title\n## Sub\n---\n> quoted *text*\n> more")),
    "<h1>Title</h1><h2>Sub</h2><hr><blockquote><p>quoted <em>text</em><br>more</p></blockquote>");
});

test("nested and ordered lists", () => {
  assert.equal(flat(render("1. one\n2. two\n   - sub a\n   - sub b\n3. three")),
    "<ol><li>one</li><li>two<ul><li>sub a</li><li>sub b</li></ul></li><li>three</li></ol>");
  assert.equal(flat(render("3. three\n4. four")), '<ol start="3"><li>three</li><li>four</li></ol>');
  assert.equal(flat(render("- a\n\t- tab nested")), "<ul><li>a<ul><li>tab nested</li></ul></li></ul>");
});

test("a list right after a sentence, as models write them", () => {
  assert.equal(flat(render("Steps:\n1. Measure\n2. Decide")),
    "<p>Steps:</p><ol><li>Measure</li><li>Decide</li></ol>");
});

test("a heading ends a list", () => {
  assert.equal(flat(render("- a\n- b\n## Next")), "<ul><li>a</li><li>b</li></ul><h2>Next</h2>");
});

test("loose lists keep paragraphs", () => {
  assert.equal(flat(render("- first\n\n- second")), "<ul><li><p>first</p></li><li><p>second</p></li></ul>");
});

test("task lists", () => {
  assert.equal(flat(render("- [ ] todo\n- [x] done")),
    '<ul><li class="task-item"><span class="task" aria-hidden="true">☐</span> todo</li>' +
    '<li class="task-item"><span class="task done" aria-hidden="true">☑</span> done</li></ul>');
});

test("tables with alignment, inline formatting and escaped pipes", () => {
  assert.equal(flat(render("| Pool | Slots | Note |\n|:--|--:|:-:|\n| GPU | 8 | `a\\|b` |\n| CPU | 4 |")),
    '<div class="table-wrap"><table><thead><tr><th class="al-l">Pool</th><th class="al-r">Slots</th>' +
    '<th class="al-c">Note</th></tr></thead><tbody><tr><td class="al-l">GPU</td><td class="al-r">8</td>' +
    '<td class="al-c"><code>a\\|b</code></td></tr><tr><td class="al-l">CPU</td><td class="al-r">4</td>' +
    '<td class="al-c"></td></tr></tbody></table></div>');
});

test("fenced code: escaped, labelled, highlighted", () => {
  const html = render("```python\ndef f(x):\n    return \"<b>\" # note\n```");
  assert.match(html, /<span class="codeblock-lang">python<\/span>/);
  assert.match(html, /<span class="tok-k">def<\/span> <span class="tok-f">f<\/span>/);
  assert.match(html, /<span class="tok-s">&quot;&lt;b&gt;&quot;<\/span> <span class="tok-c"># note<\/span>/);
  assert.ok(!html.includes("<b>"));
});

test("an unclosed fence renders as an open code block (text still streaming)", () => {
  const html = render("Here:\n```js\nconst x = 1;");
  assert.match(html, /<div class="codeblock open">/);
  assert.match(html, /<span class="tok-k">const<\/span>/);
});

test("a malicious info string cannot become a language class", () => {
  const html = render("```js\" onclick=\"x\ncode\n```");
  assert.match(html, /codeblock-lang">text</);
  assert.ok(!/class="language-/.test(html));
});

test("math: Little's Law, fractions and sub/superscripts", () => {
  assert.equal(render("$L = \\lambda W$"), '<p><span class="math">L = λ W</span></p>');
  assert.match(render("$$\\frac{N}{\\lambda}$$"), /<span class="frac"><span>N<\/span><span>λ<\/span><\/span>/);
  assert.match(render("\\(x_i^2\\)"), /x<sub>i<\/sub><sup>2<\/sup>/);
  assert.match(render("$$\nW = \\frac{L}{\\lambda}\n$$"), /<div class="math-block">W = <span class="frac">/);
});

test("prices and shell variables are not math", () => {
  assert.equal(render("It costs $5 and $10."), "<p>It costs $5 and $10.</p>");
  assert.equal(render("Set $HOME and $PATH"), "<p>Set $HOME and $PATH</p>");
  assert.equal(render("from $5-$10"), "<p>from $5-$10</p>");
});

test("code spans protect their content from math and escapes", () => {
  assert.equal(render("`echo $HOME \\n`"), "<p><code>echo $HOME \\n</code></p>");
});

// --------------------------------------------------------------------------
// Robustness
// --------------------------------------------------------------------------
test("deep nesting is bounded", () => {
  const html = render(">".repeat(3000) + " deep\n" + "- a\n".repeat(10) + "  ".repeat(500) + "- deep");
  assert.ok(html.length > 0);
});

test("hostile inputs render quickly", () => {
  const inputs = [
    "**a ".repeat(2500), "*".repeat(10000) + "a", "_a".repeat(5000), "[".repeat(10000),
    "`".repeat(10001), "$".repeat(10000), "![".repeat(5000), "| a ".repeat(3000) + "\n|---|\n",
    "https://e.com/" + "(".repeat(5000), "\\".repeat(10000), ("- x\n  ").repeat(2000),
  ];
  for (const s of inputs) {
    const t0 = Date.now();
    render(s);
    assert.ok(Date.now() - t0 < 1500, "slow input: " + JSON.stringify(s.slice(0, 20)));
  }
});

test("a long realistic answer renders fast", () => {
  const doc = ("## Section\n\nSome **text** with `code`, a [link](https://e.com) and $\\lambda$.\n\n" +
    "- item one\n- item two\n\n```python\nfor i in range(10):\n    print(i)\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n").repeat(60);
  const t0 = Date.now();
  for (let k = 0; k < 5; k++) render(doc);
  assert.ok((Date.now() - t0) / 5 < 100, "render too slow for streaming");
});

test("empty and odd inputs", () => {
  assert.equal(render(""), "");
  assert.equal(render(null), "");
  assert.equal(render("   \n\n  "), "");
  assert.equal(render("\r\nline\r\n"), "<p>line</p>");
});
