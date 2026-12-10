"""Cut a file down to its outline: signatures, types and first docstring lines.

Python uses the real AST. Everything else uses a line filter that keeps
declarations and the braces that hold them, which is crude but survives
syntax it doesn't understand.
"""

from __future__ import annotations

import ast
import re

ELIDED = "..."


def skeleton(text: str, lang: str) -> str:
    if lang == "python":
        try:
            return _python(text)
        except SyntaxError:
            pass
    if lang in ("markdown",):
        return _markdown(text)
    return _generic(text, lang)


def _first_doc_line(node: ast.AST) -> str | None:
    doc = ast.get_docstring(node, clean=True)  # type: ignore[arg-type]
    if not doc:
        return None
    return doc.strip().splitlines()[0]


def _python(text: str) -> str:
    tree = ast.parse(text)
    lines = text.splitlines()
    out: list[str] = []

    def sig(node: ast.AST) -> list[str]:
        start = node.lineno - 1  # type: ignore[attr-defined]
        if getattr(node, "decorator_list", None):
            start = min(d.lineno for d in node.decorator_list) - 1  # type: ignore[attr-defined]
        body0 = node.body[0].lineno - 1  # type: ignore[attr-defined]
        head = lines[start:body0] if body0 > start else [lines[start]]
        # one-line defs: "def f(): return 1"
        if body0 == node.lineno - 1:  # type: ignore[attr-defined]
            head = [lines[node.lineno - 1].split(":", 1)[0] + ":"]  # type: ignore[attr-defined]
        return [h for h in head if h.strip()]

    def walk(body: list[ast.stmt], depth: int) -> None:
        pad = "    " * depth
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)) and depth == 0:
                out.append(ast.get_source_segment(text, node) or "")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.extend(sig(node))
                doc = _first_doc_line(node)
                if doc:
                    out.append(f'{pad}    """{doc}"""')
                out.append(f"{pad}    {ELIDED}")
            elif isinstance(node, ast.ClassDef):
                out.extend(sig(node))
                doc = _first_doc_line(node)
                if doc:
                    out.append(f'{pad}    """{doc}"""')
                n0 = len(out)
                walk(node.body, depth + 1)
                if len(out) == n0 and not doc:
                    out.append(f"{pad}    {ELIDED}")
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and depth <= 1:
                seg = ast.get_source_segment(text, node) or ""
                first = seg.splitlines()[0] if seg else ""
                if len(seg) <= 120 and "\n" not in seg:
                    out.append(pad + seg)
                elif first:
                    out.append(pad + first.split("=", 1)[0].rstrip() + " = " + ELIDED)
            elif isinstance(node, ast.If) and depth == 0 and "__main__" in (ast.get_source_segment(text, node.test) or ""):
                out.append('if __name__ == "__main__":')
                out.append(f"    {ELIDED}")

    doc = _first_doc_line(tree)
    if doc:
        out.append(f'"""{doc}"""')
    walk(tree.body, 0)
    return "\n".join(out).strip() + "\n"


def _markdown(text: str) -> str:
    keep = []
    in_code = False
    for ln in text.splitlines():
        if ln.startswith("```"):
            in_code = not in_code
            continue
        if not in_code and ln.lstrip().startswith("#"):
            keep.append(ln)
    return "\n".join(keep) + "\n"


_DECL = re.compile(
    r"""^\s*(
        (export\s+)?(default\s+)?(async\s+)?(function|class|interface|type|enum|const\s+\w+\s*[:=]\s*(async\s*)?\(|abstract\s+class)\b
      | (pub(\([^)]*\))?\s+)?(async\s+)?(fn|struct|enum|trait|impl|mod|type|const|static)\b
      | func\b | type\s+\w+\s+(struct|interface)\b
      | (public|private|protected|internal|static|final|override|abstract|sealed|open|data)\s.*[({]\s*$
      | (def|module|class)\s
      | import\b | from\s+\S+\s+import\b | use\s | package\s | \#include
    )""",
    re.X,
)


_CONTAINER = re.compile(
    r"(export\s+)?(default\s+)?(declare\s+)?(abstract\s+)?(pub(\([^)]*\))?\s+)?(public\s+|internal\s+|sealed\s+|data\s+|open\s+)*"
    r"(class|interface|trait|impl|struct|enum|namespace|module|object|record)\b"
    r"|type\s+\w+\s+(struct|interface)\s*\{"
)
_STR = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`|//.*$')


def _braces(s: str) -> tuple[int, int]:
    s = _STR.sub("", s)
    return s.count("{"), s.count("}")


def _generic(text: str, lang: str) -> str:
    if lang in ("json", "yaml", "toml", "text", "css", "html", "sql", "shell"):
        lines = text.splitlines()
        if len(lines) <= 40:
            return text
        return "\n".join(lines[:30] + [f"{ELIDED} ({len(lines) - 30} more lines)"]) + "\n"
    out: list[str] = []
    depth = 0
    skip_until: int | None = None  # depth to get back to after an elided body
    containers: list[int] = []  # depths at which a kept container body starts
    for ln in text.splitlines():
        s = ln.strip()
        opens, closes = _braces(s)
        if skip_until is not None:
            depth += opens - closes
            if depth <= skip_until:
                skip_until = None
            continue
        in_container = bool(containers) and depth == containers[-1]
        if closes > opens and containers and depth + opens - closes < containers[-1]:
            out.append(ln.rstrip())  # closing brace of a container we kept
            containers.pop()
            depth += opens - closes
            continue
        decl = bool(_DECL.match(ln)) or (s.startswith(("@", "#[", "///", "/**", "* ", "*/")) and len(s) < 120 and (depth == 0 or in_container))
        if (decl and depth == 0) or (in_container and s):
            if s.endswith("{") and not s.startswith(("import", "use")):
                if _CONTAINER.match(s):
                    out.append(ln.rstrip())
                    depth += opens - closes
                    containers.append(depth)
                else:
                    out.append(ln.rstrip() + f" {ELIDED} }}")
                    skip_until = depth
                    depth += opens - closes
                continue
            out.append(ln.rstrip())
        depth += opens - closes
        if depth < 0:
            depth = 0
    return "\n".join(out) + "\n" if out else text[:400] + f"\n{ELIDED}\n"
