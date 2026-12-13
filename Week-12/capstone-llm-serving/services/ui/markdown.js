/* Safe Markdown for model output.
 *
 * Model output is untrusted text (a prompt can make the model write HTML or a
 * javascript: link), so this renderer never passes markup through: every
 * character of the input is HTML-escaped, and the only tags in the output are
 * the fixed ones the renderer writes itself. The only attribute that carries
 * input is a link's href, which must start with http://, https:// or mailto:.
 * Images are shown as links and never loaded. The page's Content-Security-
 * Policy is the second line of defence.
 *
 * Supports what chat answers use: paragraphs (single newlines kept), headings,
 * emphasis, inline code, fenced code with light syntax highlighting (and
 * unclosed fences, for text still streaming), lists (nested, ordered, tasks),
 * blockquotes, tables, rules, links, and simple LaTeX shown as text with
 * symbols (\lambda -> λ, fractions, sub/superscripts).
 *
 * Works in the browser (window.Markdown) and in Node (tests/ui).
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Markdown = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var MAX_DEPTH = 8;            // nested lists/quotes deeper than this render as text
  var ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  var UNESC = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" };

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) { return ESC[c]; });
  }

  function unescapeHtml(s) {
    return String(s).replace(/&(?:amp|lt|gt|quot|#39);/g, function (e) { return UNESC[e]; });
  }

  function safeHref(raw) {
    var url = unescapeHtml(raw).trim();
    return /^(?:https?:\/\/[^\s]+|mailto:[^\s]+)$/i.test(url) ? url : null;
  }

  // -------------------------------------------------------------------------
  // LaTeX -> readable HTML (no layout engine: symbols, sub/sup, fractions)
  // -------------------------------------------------------------------------
  var TEX = {
    alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ε", varepsilon: "ε", zeta: "ζ", eta: "η",
    theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ", lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π",
    rho: "ρ", sigma: "σ", tau: "τ", upsilon: "υ", phi: "φ", varphi: "φ", chi: "χ", psi: "ψ", omega: "ω",
    Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π", Sigma: "Σ", Phi: "Φ", Psi: "Ψ",
    Omega: "Ω", times: "×", cdot: "·", div: "÷", pm: "±", mp: "∓", le: "≤", leq: "≤", ge: "≥",
    geq: "≥", ne: "≠", neq: "≠", approx: "≈", equiv: "≡", sim: "∼", simeq: "≃", propto: "∝",
    infty: "∞", sum: "∑", prod: "∏", int: "∫", oint: "∮", partial: "∂", nabla: "∇", to: "→",
    rightarrow: "→", leftarrow: "←", Rightarrow: "⇒", Leftarrow: "⇐", leftrightarrow: "↔",
    Leftrightarrow: "⇔", iff: "⇔", implies: "⇒", mapsto: "↦", in: "∈", notin: "∉", ni: "∋",
    subset: "⊂", subseteq: "⊆", supset: "⊃", supseteq: "⊇", cup: "∪", cap: "∩", emptyset: "∅",
    varnothing: "∅", forall: "∀", exists: "∃", neg: "¬", lnot: "¬", land: "∧", lor: "∨", wedge: "∧",
    vee: "∨", oplus: "⊕", otimes: "⊗", ldots: "…", cdots: "⋯", dots: "…", vdots: "⋮", ddots: "⋱",
    circ: "∘", bullet: "•", star: "⋆", degree: "°", prime: "′", angle: "∠", perp: "⊥",
    parallel: "∥", langle: "⟨", rangle: "⟩", lfloor: "⌊", rfloor: "⌋", lceil: "⌈", rceil: "⌉",
    mid: "|", vert: "|", lvert: "|", rvert: "|", Vert: "‖", backslash: "\\", hbar: "ℏ", ell: "ℓ",
    Re: "ℜ", Im: "ℑ", aleph: "ℵ", log: "log", ln: "ln", lg: "lg", exp: "exp", sin: "sin", cos: "cos",
    tan: "tan", max: "max", min: "min", arg: "arg", lim: "lim", sup: "sup", inf: "inf", det: "det",
    gcd: "gcd", Pr: "Pr", mod: "mod", bmod: "mod", quad: " ", qquad: "  ",
    ",": " ", ";": " ", ":": " ", " ": " ", "!": "", "{": "{", "}": "}", "%": "%",
    "$": "$", "_": "_", "&": "&", "#": "#", "|": "‖", "\\": " ", left: "", right: "", big: "", Big: "",
    bigl: "", bigr: "", Bigl: "", Bigr: "", displaystyle: "", textstyle: "", limits: "", nolimits: ""
  };
  var TEX_TEXT = { text: 1, mathrm: 1, textrm: 1, operatorname: 1, mathit: 1, textit: 1, mathbf: 1,
    textbf: 1, boldsymbol: 1, mathsf: 1, mathtt: 1, texttt: 1, mathcal: 1, mathbb: 1, hat: 1, bar: 1,
    overline: 1, vec: 1, tilde: 1, dot: 1, widehat: 1, underline: 1 };

  function texToHtml(tex) {
    var s = String(tex), i = 0, depth = 0;

    function group() {
      // {...} or a single token
      while (s.charAt(i) === " ") i++;
      if (s.charAt(i) === "{") {
        i++;
        var html = seq("}");
        if (s.charAt(i) === "}") i++;
        return html;
      }
      return atom();
    }

    function atom() {
      var c = s.charAt(i);
      if (!c) return "";
      if (c === "\\") {
        var m = /^\\([A-Za-z]+|.)/.exec(s.slice(i));
        if (!m) { i++; return "\\"; }
        i += m[0].length;
        var name = m[1];
        if (name === "frac" || name === "dfrac" || name === "tfrac") {
          var num = group(), den = group();
          return '<span class="frac"><span>' + num + "</span><span>" + den + "</span></span>";
        }
        if (name === "sqrt") {
          if (s.charAt(i) === "[") {             // \sqrt[n]{x}: show the index as a superscript
            var close = s.indexOf("]", i);
            var idx = close > i ? s.slice(i + 1, close) : "";
            i = close > i ? close + 1 : i + 1;
            return "<sup>" + escapeHtml(idx) + '</sup>√<span class="sqrt">' + group() + "</span>";
          }
          return '√<span class="sqrt">' + group() + "</span>";
        }
        if (TEX_TEXT[name]) {
          var inner = group();
          if (name === "mathbf" || name === "textbf" || name === "boldsymbol") return "<b>" + inner + "</b>";
          if (name === "mathit" || name === "textit") return "<i>" + inner + "</i>";
          if (name === "overline" || name === "bar") return '<span class="overline">' + inner + "</span>";
          if (name === "hat" || name === "widehat") return inner + "̂";
          if (name === "vec") return inner + "⃗";
          return inner;
        }
        if (name === "begin" || name === "end") { group(); return name === "end" ? "" : " "; }
        if (Object.prototype.hasOwnProperty.call(TEX, name)) return escapeHtml(TEX[name]);
        return escapeHtml(name);            // unknown command: its name reads better than "\name"
      }
      i++;
      if (c === "{") { var g = seq("}"); if (s.charAt(i) === "}") i++; return g; }
      if (c === "~") return " ";
      if (c === "&") return " ";            // alignment in aligned/matrix environments
      return escapeHtml(c);
    }

    function seq(end) {
      if (++depth > 40) { depth--; var rest = s.slice(i); i = s.length; return escapeHtml(rest); }
      var out = "";
      while (i < s.length && s.charAt(i) !== end) {
        var c = s.charAt(i);
        if (c === "^" || c === "_") {
          i++;
          var g = group();
          out += c === "^" ? "<sup>" + g + "</sup>" : "<sub>" + g + "</sub>";
        } else if (c === "}") {
          i++;                                 // stray closing brace
        } else {
          out += atom();
        }
      }
      depth--;
      return out;
    }

    return seq("");
  }

  // -------------------------------------------------------------------------
  // Syntax highlighting (small and safe: each token is escaped on its own)
  // -------------------------------------------------------------------------
  var FAMILY = {};
  function alias(fam, names) { names.split(" ").forEach(function (n) { FAMILY[n] = fam; }); }
  alias("js", "js javascript jsx ts typescript tsx mjs cjs node");
  alias("py", "py python python3 py3 ipython");
  alias("c", "c h cpp c++ cc cxx hpp cs csharp java go golang rust rs kotlin kt swift scala php dart");
  alias("sh", "sh bash shell zsh console terminal shellsession dockerfile docker makefile make powershell ps1 hcl terraform tf");
  alias("sql", "sql mysql postgres postgresql psql sqlite plsql");
  alias("json", "json jsonc json5");
  alias("yaml", "yaml yml toml ini");
  alias("css", "css scss sass less");
  alias("markup", "html xml svg vue xhtml");

  function words(list) {
    var o = Object.create(null);
    list.split(" ").forEach(function (w) { o[w] = 1; });
    return o;
  }
  var STR_DQ = '"(?:\\\\[\\s\\S]|[^"\\\\\\n])*"?';
  var STR_SQ = "'(?:\\\\[\\s\\S]|[^'\\\\\\n])*'?";
  var STR_BT = "`(?:\\\\[\\s\\S]|[^`\\\\])*`?";
  var NUM = "\\b(?:0[xX][\\da-fA-F_]+|\\d[\\d_]*(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\b";
  var C_COMMENT = "\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?(?:\\*\\/|$)";
  var HASH_COMMENT = "#[^\\n]*";

  function spec(comment, strings, extra, kw, flags) {
    var parts = ["(" + (comment || "(?!)") + ")", "(" + strings + ")", "(" + NUM + ")",
      "([A-Za-z_$][\\w$]*)", "(" + (extra ? extra[0] : "(?!)") + ")"];
    return { re: new RegExp(parts.join("|"), "g" + (flags || "")), kw: kw, extraCls: extra ? extra[1] : "",
      ci: (flags || "").indexOf("i") >= 0 };
  }

  var SPECS = {
    js: spec(C_COMMENT, [STR_DQ, STR_SQ, STR_BT].join("|"), null, words(
      "await break case catch class const continue debugger default delete do else export extends finally for " +
      "from function if import in instanceof let new of return static super switch this throw try typeof var " +
      "void while with yield async true false null undefined NaN Infinity interface type enum implements " +
      "public private protected readonly as declare namespace abstract keyof")),
    py: spec(HASH_COMMENT, ['"""[\\s\\S]*?(?:"""|$)', "'''[\\s\\S]*?(?:'''|$)", STR_DQ, STR_SQ].join("|"),
      ["@[A-Za-z_][\\w.]*", "f"], words(
      "and as assert async await break class continue def del elif else except finally for from global if " +
      "import in is lambda nonlocal not or pass raise return try while with yield True False None self cls " +
      "match case print len range")),
    c: spec(C_COMMENT, [STR_DQ, STR_SQ, STR_BT].join("|"), ["#\\s*\\w+", "k"], words(
      "auto break case catch char class const continue default delete do double else enum explicit extern " +
      "false final float for friend goto if inline int long mutable namespace new nullptr operator override " +
      "private protected public register return short signed sizeof static struct switch template this throw " +
      "true try typedef typename union unsigned using virtual void volatile while bool string package import " +
      "func go defer chan select map range var type interface fallthrough fn let mut impl trait pub use mod " +
      "match loop where crate Self async await dyn ref move unsafe extends implements instanceof boolean byte " +
      "abstract synchronized throws val fun when object data sealed null nil None self super")),
    sh: spec(HASH_COMMENT, [STR_DQ, STR_SQ].join("|"), ["\\$\\{?[\\w@*#?]+\\}?", "v"], words(
      "if then else elif fi for while until do done case esac in function return exit export local readonly " +
      "declare unset shift source alias echo cd ls cat grep sed awk curl sudo docker kubectl git pip python " +
      "python3 npm npx node aws cdk make chmod mkdir rm cp mv set FROM RUN COPY ADD CMD ENTRYPOINT ENV ARG " +
      "WORKDIR EXPOSE USER LABEL VOLUME resource variable provider output module data")),
    sql: spec("--[^\\n]*|\\/\\*[\\s\\S]*?(?:\\*\\/|$)", STR_SQ, null, words(
      "select from where and or not insert into values update set delete create table index view drop alter " +
      "add column primary key foreign references join inner left right full outer on group by order having " +
      "limit offset distinct as union all case when then else end null is in exists between like count sum " +
      "avg min max with returning default constraint unique check asc desc true false"), "i"),
    json: spec(null, STR_DQ, null, words("true false null")),
    yaml: spec(HASH_COMMENT, [STR_DQ, STR_SQ].join("|"), ["^[ \\t-]*[\\w.$-]+(?=[ \\t]*[:=])", "p"],
      words("true false null yes no on off True False"), "m"),
    css: spec("\\/\\*[\\s\\S]*?(?:\\*\\/|$)", [STR_DQ, STR_SQ].join("|"), ["[\\w-]+(?=\\s*:[^:])", "p"],
      words("important inherit initial none auto")),
    markup: spec("<!--[\\s\\S]*?(?:-->|$)", [STR_DQ, STR_SQ].join("|"), ["<\\/?[\\w:-]+|\\/?>", "k"], words(""))
  };

  function highlight(code, lang) {
    var fam = FAMILY[String(lang || "").toLowerCase()];
    if (!fam || code.length > 30000) return escapeHtml(code);
    var sp = SPECS[fam], re = sp.re, out = "", last = 0, m;
    re.lastIndex = 0;
    while ((m = re.exec(code))) {
      if (!m[0]) { re.lastIndex++; continue; }
      var t = m[0], cls = "";
      if (m[1]) cls = "c";
      else if (m[2]) cls = fam === "json" && /^\s*:/.test(code.slice(re.lastIndex, re.lastIndex + 8)) ? "p" : "s";
      else if (m[3]) cls = "n";
      else if (m[4]) {
        if (sp.kw[sp.ci ? t.toLowerCase() : t]) cls = "k";
        else if (fam === "markup" && code.charAt(re.lastIndex) === "=") cls = "p";
        else if (fam !== "sql" && /^\s*\(/.test(code.slice(re.lastIndex, re.lastIndex + 4))) cls = "f";
        else if (fam !== "sql" && fam !== "sh" && /^[A-Z][a-z]\w*$/.test(t)) cls = "t";
      } else if (m[5]) cls = sp.extraCls;
      out += escapeHtml(code.slice(last, m.index));
      out += cls ? '<span class="tok-' + cls + '">' + escapeHtml(t) + "</span>" : escapeHtml(t);
      last = re.lastIndex;
    }
    return out + escapeHtml(code.slice(last));
  }

  // -------------------------------------------------------------------------
  // Inline
  // -------------------------------------------------------------------------
  // Placeholders hold finished HTML (code, math, links) while the remaining
  // text is escaped and formatted. \u0000 cannot occur in the input (removed).
  function inline(src) {
    var stash = [];
    function hold(html) { stash.push(html); return "\u0000" + (stash.length - 1) + "\u0000"; }
    var s = String(src);

    // Order matters: code spans keep their backslashes and dollars; math keeps
    // its backslashes; only then do backslash escapes apply. (A captured
    // prefix stands in for lookbehind, which older Safari cannot parse.)
    s = s.replace(/(^|[^\\`])(`+)([^`]|[^`][\s\S]*?[^`])\2(?!`)/g, function (_, pre, ticks, code) {
      return pre + hold("<code>" + escapeHtml(code.replace(/^ ([\s\S]*) $/, "$1")) + "</code>");
    });
    s = s.replace(/(^|[^\\])(?:\$\$([^$]+?)\$\$|\\\(([\s\S]+?)\\\)|\$(?=[^\s$])([^$\n]*?[^\s$\\])\$(?!\d))/g,
      function (_, pre, display, paren, plain) {
        var tex = display || paren || plain;
        return pre + hold('<span class="math' + (display ? " math-display" : "") + '">' + texToHtml(tex) + "</span>");
      });
    s = s.replace(/\\([\\`*_{}\[\]()#+\-.!~|$<>])/g, function (_, c) { return hold(escapeHtml(c)); });

    s = escapeHtml(s);

    s = s.replace(/(!?)\[([^\]\n]*)\]\(\s*((?:[^\s()]|\([^\s()]*\))+)(?:\s+&quot;[^\n]*?&quot;)?\s*\)/g,
      function (_, bang, text, url) {
        var href = safeHref(url);
        var label = text || escapeHtml(unescapeHtml(url));
        if (!href) return label;
        return hold('<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener noreferrer nofollow">' +
          (bang ? "[image] " : "") + label + "</a>");
      });
    s = s.replace(/&lt;((?:https?:\/\/|mailto:)[^\s&]+(?:&amp;[^\s&]+)*)&gt;/gi, function (_, url) {
      var href = safeHref(url);
      return href ? hold('<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener noreferrer nofollow">' + url + "</a>") : _;
    });
    s = s.replace(/\bhttps?:\/\/(?:(?!&lt;|&gt;|&quot;|&#39;)[^\s\u0000])+/gi, function (m) {
      var url = m.replace(/(?:[.,;:!?)\]*_~]|&#39;|&quot;)+$/, "");
      if ((url.match(/\(/g) || []).length > (url.match(/\)/g) || []).length && m.charAt(url.length) === ")") {
        url += ")";                          // keep a balanced closing paren (wiki links)
      }
      var href = safeHref(url);
      if (!href) return m;
      return hold('<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener noreferrer nofollow">' + url + "</a>") +
        m.slice(url.length);
    });

    s = s.replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^\w])__(?=\S)([\s\S]*?\S)__(?!\w)/g, "$1<strong>$2</strong>");
    s = s.replace(/(^|[^\w*])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![\w*])/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^\w_])_(?=[^\s_])([^_\n]*?[^\s_])_(?![\w_])/g, "$1<em>$2</em>");
    s = s.replace(/~~(?=\S)([\s\S]*?\S)~~/g, "<del>$1</del>");

    for (var guard = 0; guard < 5 && s.indexOf("\u0000") >= 0; guard++) {
      s = s.replace(/\u0000(\d+)\u0000/g, function (_, n) { return stash[+n]; });
    }
    return s.replace(/\u0000/g, "");
  }

  function inlineLines(lines) {
    return inline(lines.join("\n").trim()).replace(/ *\n/g, "<br>");
  }

  // -------------------------------------------------------------------------
  // Blocks
  // -------------------------------------------------------------------------
  var LIST_RE = /^([ \t]*)([-*+]|\d{1,9}[.)])(?:[ \t]+(.*))?$/;
  var BLOCK_START = /^ {0,3}(?:#{1,6}[ \t]|`{3,}|~{3,}|>)/;
  var RULE_RE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;

  function indentOf(line) {
    var m = /^[ \t]*/.exec(line)[0];
    return m.replace(/\t/g, "    ").length;
  }

  // Remove up to n columns of leading whitespace (a tab counts as 4).
  function stripIndent(line, n) {
    var k = 0, col = 0;
    while (k < line.length && col < n) {
      var ch = line.charAt(k);
      if (ch === " ") col += 1;
      else if (ch === "\t") col += 4;
      else break;
      k++;
    }
    return line.slice(k);
  }

  function isBlank(line) { return /^\s*$/.test(line); }

  function isDelimRow(line) {
    return /^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/.test(line) &&
      (line.indexOf("|") >= 0 || /-.*-/.test(line));
  }

  function splitRow(line) {
    var s = line.trim();
    if (s.charAt(0) === "|") s = s.slice(1);
    if (s.slice(-1) === "|" && s.slice(-2) !== "\\|") s = s.slice(0, -1);
    var cells = [], cur = "", code = false;
    for (var k = 0; k < s.length; k++) {
      var ch = s.charAt(k);
      if (ch === "\\" && s.charAt(k + 1) === "|") { cur += "\\|"; k++; continue; }
      if (ch === "`") code = !code;
      if (ch === "|" && !code) { cells.push(cur.trim()); cur = ""; continue; }
      cur += ch;
    }
    cells.push(cur.trim());
    return cells;
  }

  function codeBlock(code, info, open) {
    var lang = (String(info || "").trim().split(/\s+/)[0] || "").toLowerCase();
    if (!/^[\w+#.-]{1,24}$/.test(lang)) lang = "";
    return '<div class="codeblock' + (open ? " open" : "") + '"><div class="codeblock-head"><span class="codeblock-lang">' +
      escapeHtml(lang || "text") + '</span><button type="button" class="codeblock-copy" data-copy-code>Copy</button></div>' +
      "<pre><code" + (lang ? ' class="language-' + escapeHtml(lang) + '"' : "") + ">" + highlight(code, lang) +
      "</code></pre></div>";
  }

  function table(lines, i) {
    var head = splitRow(lines[i]);
    var aligns = splitRow(lines[i + 1]).map(function (c) {
      var l = c.charAt(0) === ":", r = c.slice(-1) === ":";
      return l && r ? "al-c" : r ? "al-r" : l ? "al-l" : "";
    });
    var n = head.length;
    function cell(tag, text, k) {
      var cls = aligns[k] ? ' class="' + aligns[k] + '"' : "";
      return "<" + tag + cls + ">" + inline(text || "") + "</" + tag + ">";
    }
    var html = "<thead><tr>" + head.map(function (c, k) { return cell("th", c, k); }).join("") + "</tr></thead><tbody>";
    var j = i + 2;
    while (j < lines.length && !isBlank(lines[j]) && lines[j].indexOf("|") >= 0) {
      var row = splitRow(lines[j]);
      var cells = [];
      for (var k = 0; k < n; k++) cells.push(cell("td", row[k], k));
      html += "<tr>" + cells.join("") + "</tr>";
      j++;
    }
    return { html: '<div class="table-wrap"><table>' + html + "</tbody></table></div>", next: j };
  }

  function list(lines, start, depth) {
    var first = LIST_RE.exec(lines[start]);
    var base = indentOf(first[1]);
    var ordered = /\d/.test(first[2]);
    var items = [], cur = null, loose = false, i = start;
    while (i < lines.length) {
      var line = lines[i];
      if (isBlank(line)) {
        var j = i + 1;
        while (j < lines.length && isBlank(lines[j])) j++;
        if (j >= lines.length) break;
        var nm = LIST_RE.exec(lines[j]);
        var nInd = nm ? indentOf(nm[1]) : -1;
        var sibling = nm && nInd >= base && nInd <= base + 1 && /\d/.test(nm[2]) === ordered;
        if (sibling || indentOf(lines[j]) > base + 1) {
          if (cur) cur.lines.push("");
          if (sibling) loose = true;
          i = j;
          continue;
        }
        break;
      }
      var m = LIST_RE.exec(line);
      var ind = indentOf(line);
      if (m && ind >= base && ind <= base + 1) {
        if (/\d/.test(m[2]) !== ordered) break;           // a different kind of list starts here
        cur = { lines: [m[3] || ""], indent: ind + m[2].length + 1, num: ordered ? parseInt(m[2], 10) : 0 };
        items.push(cur);
        i++;
        continue;
      }
      if (ind <= base && (BLOCK_START.test(line) || RULE_RE.test(line))) break;  // a heading etc. ends it
      if (ind > base || !isBlank(lines[i - 1])) {         // continuation: indented, or lazy
        cur.lines.push(stripIndent(line, Math.min(ind, cur.indent)));
        i++;
        continue;
      }
      break;
    }
    var tag = ordered ? "ol" : "ul";
    var startAttr = ordered && items.length && items[0].num !== 1 ? ' start="' + items[0].num + '"' : "";
    var html = items.map(function (it) {
      var task = /^\[([ xX])\][ \t]+/.exec(it.lines[0]);
      if (task) it.lines[0] = it.lines[0].slice(task[0].length);
      var body = blocks(it.lines, depth + 1);
      if (!loose) body = body.replace(/^<p>([\s\S]*?)<\/p>/, "$1");
      var mark = task ? '<span class="task' + (task[1] === " " ? "" : " done") + '" aria-hidden="true">' +
        (task[1] === " " ? "☐" : "☑") + "</span> " : "";
      return "<li" + (task ? ' class="task-item"' : "") + ">" + mark + body + "</li>";
    }).join("");
    return { html: "<" + tag + startAttr + ">" + html + "</" + tag + ">", next: i };
  }

  function blocks(lines, depth) {
    if (depth > MAX_DEPTH) return "<p>" + inlineLines(lines) + "</p>";
    var out = [], para = [], i = 0, m;
    function flush() {
      if (para.length) { out.push("<p>" + inlineLines(para) + "</p>"); para = []; }
    }
    while (i < lines.length) {
      var line = lines[i];
      if (isBlank(line)) { flush(); i++; continue; }

      if ((m = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line)) && !(m[1].charAt(0) === "`" && m[2].indexOf("`") >= 0)) {
        flush();
        var fence = m[1], indent = /^ */.exec(line)[0].length, code = [], j = i + 1, closed = false;
        var closeRe = new RegExp("^ {0,3}" + (fence.charAt(0) === "`" ? "`" : "~") + "{" + fence.length + ",}\\s*$");
        var strip = new RegExp("^ {0," + indent + "}");
        while (j < lines.length) {
          if (closeRe.test(lines[j])) { closed = true; break; }
          code.push(indent ? lines[j].replace(strip, "") : lines[j]);
          j++;
        }
        out.push(codeBlock(code.join("\n"), m[2], !closed));
        i = closed ? j + 1 : j;
        continue;
      }

      if ((m = /^ {0,3}(\$\$|\\\[)\s*(.*)$/.exec(line))) {
        var closer = m[1] === "$$" ? /^(.*?)\$\$\s*$/ : /^(.*?)\\\]\s*$/;
        var body = [], k = i, rest = m[2], done = false;
        var one = closer.exec(rest);
        if (one) { body.push(one[1]); done = true; k = i + 1; }
        else {
          if (rest) body.push(rest);
          for (k = i + 1; k < lines.length; k++) {
            var c = closer.exec(lines[k]);
            if (c) { body.push(c[1]); done = true; k++; break; }
            body.push(lines[k]);
          }
        }
        if (done || k >= lines.length) {
          flush();
          out.push('<div class="math-block">' + texToHtml(body.join(" ")) + "</div>");
          i = k;
          continue;
        }
      }

      if ((m = /^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$/.exec(line))) {
        flush();
        var level = m[1].length;
        out.push("<h" + level + ">" + inline(m[2]) + "</h" + level + ">");
        i++;
        continue;
      }

      if (RULE_RE.test(line)) {
        flush();
        out.push("<hr>");
        i++;
        continue;
      }

      if (/^ {0,3}>/.test(line)) {
        flush();
        var quote = [];
        while (i < lines.length && (/^ {0,3}>/.test(lines[i]) || (quote.length && !isBlank(lines[i]) &&
            !isBlank(lines[i - 1]) && !LIST_RE.test(lines[i])))) {
          quote.push(lines[i].replace(/^ {0,3}> ?/, ""));
          i++;
        }
        out.push("<blockquote>" + blocks(quote, depth + 1) + "</blockquote>");
        continue;
      }

      if (line.indexOf("|") >= 0 && i + 1 < lines.length && isDelimRow(lines[i + 1])) {
        flush();
        var t = table(lines, i);
        out.push(t.html);
        i = t.next;
        continue;
      }

      if (LIST_RE.test(line) && (LIST_RE.exec(line)[3] !== undefined || !para.length)) {
        flush();
        var l = list(lines, i, depth);
        out.push(l.html);
        i = l.next;
        continue;
      }

      para.push(line);
      i++;
    }
    flush();
    return out.join("\n");
  }

  function render(src) {
    var text = String(src == null ? "" : src).replace(/\r\n?/g, "\n").replace(/\u0000/g, "");
    return blocks(text.split("\n"), 0);
  }

  return { render: render, escapeHtml: escapeHtml, highlight: highlight, texToHtml: texToHtml };
});
