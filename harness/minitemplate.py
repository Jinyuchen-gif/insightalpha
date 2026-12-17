"""Minimal Jinja2-compatible template engine (stdlib-only).

Supports the subset used by templates/bb_report.html.j2:
    {{ expr }}            variable / attribute / item / arithmetic / inline-ternary /
                          filters (|format, |lower, |upper, |safe)
    {% for a[, b] in seq %}...{% endfor %}
    {% if cond %}...{% elif %}...{% else %}...{% endif %}

Expressions are evaluated against the render context with a safe resolver that
supports attribute access (a.b), item access (a["k"], a.k, a[i]), method calls with
literal/context args (.items(), .get(k, d)), arithmetic (+, -, *), string literals,
comparisons, `and`/`or`, `is none` / `is not none`, `loop.index`, and slicing
(`seq[:1]`). Filters: format / lower / upper / safe.

This removes the jinja2 external dependency so the pipeline runs offline and is
fully reproducible on any Python 3.10+.
"""

import re


class TemplateError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Tokenizer
# --------------------------------------------------------------------------- #

TOKEN_RE = re.compile(r"({%.*?%}|{{.*?}})", re.DOTALL)


def _tokenize(text):
    tokens = []
    pos = 0
    for m in TOKEN_RE.finditer(text):
        if m.start() > pos:
            tokens.append(("text", text[pos:m.start()]))
        raw = m.group(0)
        if raw.startswith("{%"):
            tokens.append(("stmt", raw[2:-2].strip()))
        else:
            tokens.append(("expr", raw[2:-2].strip()))
        pos = m.end()
    if pos < len(text):
        tokens.append(("text", text[pos:]))
    return tokens


# --------------------------------------------------------------------------- #
# Expression evaluation
# --------------------------------------------------------------------------- #

_FILTERS = {
    "lower": lambda v: str(v).lower(),
    "upper": lambda v: str(v).upper(),
    "safe": lambda v: v,          # mark as safe; caller str()-ifies
    # Jinja2 `{{ "fmt"|format(v) }}` == `"fmt" % v`; first arg is the format string
    "format": lambda fmt, v: fmt % (v,),
}


def _split_top(expr, sep):
    """Split expr on sep at the top level (respecting (), [], quotes)."""
    parts, depth, i, start = [], 0, 0, 0
    quote = None
    while i < len(expr):
        c = expr[i]
        if quote:
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif c == sep and depth == 0:
            parts.append(expr[start:i].strip())
            start = i + 1
        i += 1
    parts.append(expr[start:].strip())
    return parts


def _resolve(expr, ctx):
    """Resolve a name/path/arithmetic expression against ctx."""
    expr = expr.strip()

    # string literal
    if len(expr) >= 2 and expr[0] in "'\"" and expr[-1] == expr[0]:
        return expr[1:-1]

    # loop
    _loop = ctx.get("_loop")
    if expr == "loop.index":
        return _loop.index if _loop else 1
    if expr == "loop.index0":
        return _loop.index0 if _loop else 0
    if expr == "loop":
        return _loop

    # booleans / none
    if expr == "true":
        return True
    if expr == "false":
        return False
    if expr == "none":
        return None

    # numeric literal
    try:
        return float(expr) if "." in expr else int(expr)
    except ValueError:
        pass

    # arithmetic: + - *  (handle top-level, right-to-left safe for -)
    for op in ("+", "-", "*"):
        parts = _split_top(expr, op)
        if len(parts) > 1:
            vals = [_resolve(p, ctx) for p in parts]
            if op == "+":
                return vals[0] + vals[1]
            if op == "-":
                return vals[0] - vals[1]
            if op == "*":
                acc = 1.0
                for v in vals:
                    acc *= v
                return acc

    # slicing: seq[:1]
    m = re.match(r"(.+?)\[(\d*):(\d*)\]$", expr)
    if m:
        seq = _resolve(m.group(1), ctx)
        lo = int(m.group(2)) if m.group(2) else None
        hi = int(m.group(3)) if m.group(3) else None
        return seq[lo:hi]

    # item access: a[i] or a["k"]
    m = re.match(r"(.+?)\[(.+?)\]$", expr)
    if m:
        obj = _resolve(m.group(1), ctx)
        key = m.group(2).strip()
        if key.startswith(("'", '"')):
            key = key[1:-1]
        else:
            key = _resolve(key, ctx)
        return obj[key]

    # method call: a.method(arg1, arg2) — args may be literals or resolved
    m = re.match(r"(.+?)\.(\w+)\((.*)\)$", expr)
    if m:
        obj = _resolve(m.group(1), ctx)
        meth = m.group(2)
        argstr = m.group(3).strip()
        args = []
        if argstr:
            for a in _split_top(argstr, ","):
                a = a.strip()
                if a.startswith(("'", '"')):
                    args.append(a[1:-1])
                else:
                    args.append(_resolve(a, ctx))
        return getattr(obj, meth)(*args)

    # dotted path
    parts = expr.split(".")
    val = ctx
    for p in parts:
        p = p.strip()
        if val is None:
            return None
        if isinstance(val, dict):
            val = val.get(p)
        elif isinstance(val, (list, tuple)) and p.isdigit():
            val = val[int(p)]
        elif hasattr(val, p):
            val = getattr(val, p)
        else:
            return None
    return val


def _E(expr, ctx):
    """Evaluate a {{ ... }} expression, including filters and inline ternary."""
    expr = expr.strip()

    # inline ternary: A if cond else B  (lazy: only evaluate the chosen branch)
    m = re.match(r"(.+?)\s+if\s+(.+?)\s+else\s+(.+)$", expr)
    if m:
        truthy_expr = m.group(1).strip()
        cond = m.group(2).strip()
        falsey_expr = m.group(3).strip()
        return _E(truthy_expr if _T(cond, ctx) else falsey_expr, ctx)

    # filters: value | filter | filter(arg)
    if "|" in expr:
        parts = [p.strip() for p in expr.split("|")]
        val = _resolve(parts[0], ctx)
        for f in parts[1:]:
            mf = re.match(r"(\w+)\((.*)\)$", f)
            if mf:
                fname, argstr = mf.group(1), mf.group(2)
                fn = _FILTERS.get(fname)
                if fn is None:
                    return ""
                if argstr.strip():
                    args = []
                    for a in _split_top(argstr, ","):
                        a = a.strip()
                        if a.startswith(("'", '"')):
                            args.append(a[1:-1])
                        else:
                            args.append(_resolve(a, ctx))
                    val = fn(val, *args)
                else:
                    val = fn(val)
            else:
                fn = _FILTERS.get(f)
                if fn is None:
                    return ""
                val = fn(val)
        return val

    return _resolve(expr, ctx)


def _split_word(expr, word):
    """Split expr on a top-level word (e.g. 'and'/'or'), respecting quotes/brackets."""
    parts, depth, i, start = [], 0, 0, 0
    quote = None
    n = len(word)
    while i < len(expr):
        c = expr[i]
        if quote:
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif depth == 0 and expr[i:i + n] == word:
            parts.append(expr[start:i].strip())
            start = i + n
            i += n - 1
        i += 1
    parts.append(expr[start:].strip())
    return parts


def _T(cond, ctx):
    """Evaluate a {% if %} condition with short-circuit and/or."""
    cond = cond.strip()

    # handle `and` / `or` (top-level, short-circuit)
    for op in (" and ", " or "):
        parts = _split_word(cond, op.strip())
        if len(parts) > 1:
            if op == " and ":
                return all(_T(p, ctx) for p in parts)
            return any(_T(p, ctx) for p in parts)

    # `x is not none`
    m = re.match(r"(.+?)\s+is\s+not\s+none\s*$", cond)
    if m:
        return _resolve(m.group(1).strip(), ctx) is not None
    # `x is none`
    m = re.match(r"(.+?)\s+is\s+none\s*$", cond)
    if m:
        return _resolve(m.group(1).strip(), ctx) is None

    # comparisons (multi-char operators first, then single-char)
    for op in (">=", "<=", "==", "!=", ">", "<"):
        parts = _split_word(cond, op)
        if len(parts) > 1:
            lv = _resolve(parts[0].strip(), ctx)
            rv = _resolve(parts[1].strip(), ctx)
            return {
                ">=": lv >= rv, "<=": lv <= rv, "==": lv == rv,
                "!=": lv != rv, ">": lv > rv, "<": lv < rv,
            }[op]

    # truthiness
    return bool(_resolve(cond, ctx))


# --------------------------------------------------------------------------- #
# Compile + render
# --------------------------------------------------------------------------- #

def _compile(tokens):
    src = ["def _render(_emit, _ctx, _env):",
           "    _loop = _env['loop']"]
    indent = 1  # current indentation level (in units of 4 spaces)

    def ind():
        return "    " * indent

    for kind, val in tokens:
        if kind == "text":
            src.append(f"{ind()}_emit({val!r})")
        elif kind == "expr":
            src.append(f"{ind()}_emit(_E({val!r}, _ctx))")
        elif kind == "stmt":
            stmt = val
            if stmt.startswith("for "):
                m = re.match(r"for\s+(.+?)\s+in\s+(.+?)\s*$", stmt)
                if not m:
                    raise TemplateError(f"unsupported for: {stmt}")
                varspec, seq = m.group(1), m.group(2)
                varspec = varspec.strip()
                src.append(f"{ind()}_loop.push()")
                if "," in varspec:
                    names = [n.strip() for n in varspec.split(",")]
                    src.append(f"{ind()}for _i, _item in enumerate(_resolve({seq!r}, _ctx)):")
                    indent += 1
                    src.append(f"{ind()}_loop['index'] = _i + 1")
                    src.append(f"{ind()}_loop['index0'] = _i")
                    src.append(f"{ind()}{', '.join(names)} = _item")
                    # expose loop vars to the expression resolver
                    for n in names:
                        src.append(f"{ind()}_ctx['{n}'] = {n}")
                else:
                    src.append(f"{ind()}for _i, {varspec} in enumerate(_resolve({seq!r}, _ctx)):")
                    indent += 1
                    src.append(f"{ind()}_loop['index'] = _i + 1")
                    src.append(f"{ind()}_loop['index0'] = _i")
                    src.append(f"{ind()}_ctx['{varspec}'] = {varspec}")
            elif stmt.startswith("if "):
                src.append(f"{ind()}if _T({stmt[3:].strip()!r}, _ctx):")
                indent += 1
            elif stmt.startswith("elif "):
                indent -= 1
                src.append(f"{ind()}elif _T({stmt[5:].strip()!r}, _ctx):")
                indent += 1
            elif stmt == "else":
                indent -= 1
                src.append(f"{ind()}else:")
                indent += 1
            elif stmt == "endif":
                indent -= 1
            elif stmt == "endfor":
                indent -= 1
                src.append(f"{ind()}_loop.pop()")
            else:
                raise TemplateError(f"unsupported statement: {stmt}")
    return "\n".join(src)


def render_template(template_text: str, ctx: dict) -> str:
    tokens = _tokenize(template_text)
    source = _compile(tokens)

    class Loop:
        def __init__(self):
            self.index = 1
            self.index0 = 0
            self.stack = []

        def __getitem__(self, key):
            return getattr(self, key)

        def __setitem__(self, key, value):
            setattr(self, key, value)

        def push(self):
            self.stack.append((self.index, self.index0))

        def pop(self):
            if self.stack:
                self.index, self.index0 = self.stack.pop()

    env = {"loop": Loop()}
    ctx["_loop"] = env["loop"]
    out = []

    def _emit(s):
        out.append(s if isinstance(s, str) else str(s))

    ns = {}
    exec(source, {"_emit": _emit, "_E": _E, "_T": _T, "_resolve": _resolve}, ns)  # noqa: S102
    ns["_render"](_emit, ctx, env)
    return "".join(out)
