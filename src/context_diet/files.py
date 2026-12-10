"""Which files exist, what they import, and how big they are."""

from __future__ import annotations

import ast
import fnmatch
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "dist", "build", "target", "__pycache__", ".next", ".nuxt",
             ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "coverage", ".gradle", ".idea", ".vscode", "vendor", ".terraform"}
SKIP_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "poetry.lock", "uv.lock", "Cargo.lock", "go.sum",
              "composer.lock", "Gemfile.lock", "Pipfile.lock"}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".tar", ".jar", ".class", ".so", ".dll",
              ".dylib", ".exe", ".bin", ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".mp3", ".wav", ".pyc", ".db", ".sqlite", ".wasm",
              ".lockb", ".parquet", ".pkl", ".pt", ".onnx", ".safetensors"}
MAX_BYTES = 400_000

LANG = {".py": "python", ".ts": "ts", ".tsx": "ts", ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js", ".go": "go", ".rs": "rust",
        ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".php": "php", ".cs": "csharp", ".swift": "swift", ".c": "c", ".h": "c",
        ".cpp": "cpp", ".hpp": "cpp", ".md": "markdown", ".toml": "toml", ".yaml": "yaml", ".yml": "yaml", ".json": "json",
        ".sql": "sql", ".sh": "shell", ".css": "css", ".scss": "css", ".html": "html", ".vue": "vue", ".svelte": "svelte"}


@dataclass
class SourceFile:
    path: str  # posix, relative to root
    text: str
    lang: str
    imports: list[str] = field(default_factory=list)  # resolved repo paths

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.text)


def estimate_tokens(text: str) -> int:
    """~4 chars per token for prose, a bit denser for code. Uses tiktoken if
    it happens to be installed, otherwise a fast heuristic that tracks it
    within ~10% on typical source files."""
    try:

        return len(_ENC().encode(text, disallowed_special=()))
    except Exception:
        words = len(re.findall(r"\w+", text))
        symbols = len(re.findall(r"[^\w\s]", text))
        return max(1, int(words * 1.15 + symbols * 0.6))


_enc = None


def _ENC():  # noqa: N802
    global _enc
    if _enc is None:
        import tiktoken  # type: ignore

        _enc = tiktoken.get_encoding("cl100k_base")
    return _enc


def _gitignore_patterns(root: Path) -> list[str]:
    p = root / ".gitignore"
    if not p.is_file():
        return []
    return [ln.strip() for ln in p.read_text(errors="replace").splitlines() if ln.strip() and not ln.startswith("#") and not ln.startswith("!")]


def _ignored(rel: str, patterns: list[str]) -> bool:
    for pat in patterns:
        pat = pat.rstrip("/")
        anchored = pat.startswith("/")
        pat = pat.lstrip("/")
        if anchored:
            if fnmatch.fnmatch(rel, pat) or rel.startswith(pat + "/"):
                return True
        elif fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pat) or any(
                fnmatch.fnmatch(part, pat) for part in rel.split("/")[:-1]) or fnmatch.fnmatch(rel, "*/" + pat):
            return True
    return False


def list_files(root: Path) -> list[str]:
    """Tracked + untracked-but-not-ignored files when in a git repo, else a walk honouring .gitignore."""
    try:
        p = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=root, capture_output=True, text=True, timeout=30)
        if p.returncode == 0 and p.stdout.strip():
            return sorted({ln for ln in p.stdout.splitlines() if ln and not any(part in SKIP_DIRS for part in ln.split("/"))})
    except (OSError, subprocess.SubprocessError):
        pass
    pats = _gitignore_patterns(root)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not _ignored(f"{rel_dir}/{d}".lstrip("./"), pats))
        for f in sorted(filenames):
            rel = f"{rel_dir}/{f}".lstrip("./") if rel_dir != "." else f
            if not _ignored(rel, pats):
                out.append(rel)
    return out


def load(root: Path, rel: str) -> SourceFile | None:
    name = rel.rsplit("/", 1)[-1]
    ext = PurePosixPath(rel).suffix.lower()
    if name in SKIP_FILES or ext in BINARY_EXT or name.endswith((".min.js", ".min.css", ".map")):
        return None
    p = root / rel
    try:
        if p.stat().st_size > MAX_BYTES:
            return None
        data = p.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:4096]:
        return None
    text = data.decode("utf-8", errors="replace")
    lang = LANG.get(ext, "text")
    return SourceFile(rel, text, lang)


# ------------------------------------------------------------------ imports

_JS_IMPORT = re.compile(r"""(?:import\s[^'"]*?from\s*|import\s*\(\s*|require\s*\(\s*|export\s[^'"]*?from\s*|import\s+)['"]([^'"]+)['"]""")
_GO_IMPORT = re.compile(r'^\s*(?:import\s+)?(?:\w+\s+)?"([^"]+)"', re.M)
_RS_USE = re.compile(r"^\s*(?:pub\s+)?(?:use\s+crate::([\w:]+)|mod\s+(\w+)\s*;)", re.M)


def _python_imports(sf: SourceFile) -> list[tuple[str, int]]:
    """(module, level) pairs."""
    try:
        tree = ast.parse(sf.text)
    except SyntaxError:
        return [(m, 0) for m in re.findall(r"^\s*(?:from|import)\s+([\w.]+)", sf.text, re.M)]
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            out.append((base, node.level))
            out += [((base + "." if base else "") + a.name, node.level) for a in node.names]
    return out


def resolve_imports(files: dict[str, SourceFile]) -> None:
    paths = set(files)
    py_modules: dict[str, str] = {}
    for p in paths:
        if p.endswith(".py"):
            parts = p[:-3].split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            for i in range(len(parts)):
                py_modules.setdefault(".".join(parts[i:]), p)  # also match without the src/ prefix
    go_mod = ""
    if "go.mod" in files:
        m = re.search(r"^module\s+(\S+)", files["go.mod"].text, re.M)
        go_mod = m.group(1) if m else ""

    for sf in files.values():
        found: list[str] = []
        d = PurePosixPath(sf.path).parent
        if sf.lang == "python":
            for mod, level in _python_imports(sf):
                if level:
                    base = d
                    for _ in range(level - 1):
                        base = base.parent
                    cand = (base / mod.replace(".", "/")).as_posix() if mod else base.as_posix()
                    for c in (cand + ".py", cand + "/__init__.py"):
                        if c in paths:
                            found.append(c)
                elif mod in py_modules:
                    found.append(py_modules[mod])
        elif sf.lang in ("ts", "js", "vue", "svelte"):
            for spec in _JS_IMPORT.findall(sf.text):
                if not spec.startswith((".", "/", "@/", "~/")):
                    continue
                spec = spec.replace("@/", "src/", 1).replace("~/", "src/", 1)
                base = PurePosixPath(spec.lstrip("/")) if spec.startswith(("src/", "/")) else d / spec
                norm = os.path.normpath(base.as_posix()).replace(os.sep, "/")
                for c in (norm, *(norm + e for e in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte")),
                          *(norm + "/index" + e for e in (".ts", ".tsx", ".js", ".jsx"))):
                    if c in paths:
                        found.append(c)
                        break
                else:
                    stem = os.path.splitext(norm)[0]  # import of './x.js' that is really x.ts
                    for e in (".ts", ".tsx"):
                        if stem + e in paths:
                            found.append(stem + e)
                            break
        elif sf.lang == "go" and go_mod:
            for imp in _GO_IMPORT.findall(sf.text):
                if imp.startswith(go_mod + "/"):
                    pkg = imp[len(go_mod) + 1:]
                    found += [p for p in paths if p.startswith(pkg + "/") and p.endswith(".go") and "/" not in p[len(pkg) + 1:]]
        elif sf.lang == "rust":
            for use, mod in _RS_USE.findall(sf.text):
                target = (use.split("::")[0] if use else mod)
                for c in (f"src/{target}.rs", f"src/{target}/mod.rs", (d / f"{target}.rs").as_posix(), (d / target / "mod.rs").as_posix()):
                    if c in paths:
                        found.append(c)
                        break
        sf.imports = sorted(set(f for f in found if f != sf.path))
