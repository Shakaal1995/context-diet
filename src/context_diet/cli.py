"""context-diet: pack the parts of a repo that matter for a task into a token budget."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .files import list_files, load, resolve_imports
from .pack import RENDERERS, build
from .rank import rank


def _safe_console() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def parse_budget(s: str) -> int:
    s = s.strip().lower().replace(",", "").replace("_", "")
    mult = 1
    if s.endswith("k"):
        mult, s = 1_000, s[:-1]
    elif s.endswith("m"):
        mult, s = 1_000_000, s[:-1]
    try:
        v = int(float(s) * mult)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"bad budget: {s!r} (try 32k or 120000)") from e
    if v < 200:
        raise argparse.ArgumentTypeError("budget must be at least 200 tokens")
    return v


def collect(root: Path, include: list[str], exclude: list[str]):
    import fnmatch

    files = {}
    for rel in list_files(root):
        if include and not any(fnmatch.fnmatch(rel, g) for g in include):
            continue
        if any(fnmatch.fnmatch(rel, g) for g in exclude):
            continue
        sf = load(root, rel)
        if sf is not None:
            files[rel] = sf
    resolve_imports(files)
    return files


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    ap = argparse.ArgumentParser(prog="context-diet", description=__doc__)
    ap.add_argument("task", nargs="?", default="", help="what you're about to ask the model to do")
    ap.add_argument("-C", "--root", default=".", help="repository root (default: .)")
    ap.add_argument("-b", "--budget", type=parse_budget, default=parse_budget("32k"), help="token budget, e.g. 16k, 120000 (default 32k)")
    ap.add_argument("-f", "--focus", action="append", default=[], help="file that must be included (repeatable)")
    ap.add_argument("-i", "--include", action="append", default=[], help="only consider paths matching this glob (repeatable)")
    ap.add_argument("-x", "--exclude", action="append", default=[], help="skip paths matching this glob (repeatable)")
    ap.add_argument("--format", choices=sorted(RENDERERS), default="markdown")
    ap.add_argument("--plan", action="store_true", help="show what would be packed and why, without the content")
    ap.add_argument("--skeleton", action="store_true", help="outlines only, no full files")
    ap.add_argument("--min-score", type=float, default=0.05, help="files scoring below this are only listed by name")
    ap.add_argument("--no-git", action="store_true", help="ignore git history when ranking")
    ap.add_argument("-o", "--output", help="write to a file instead of stdout")
    ap.add_argument("--version", action="version", version=f"context-diet {__version__}")
    a = ap.parse_args(argv)

    root = Path(a.root).resolve()
    if not root.is_dir():
        print(f"context-diet: not a directory: {root}", file=sys.stderr)
        return 2
    focus = [Path(f).as_posix().lstrip("./") if not Path(f).is_absolute() else Path(f).resolve().relative_to(root).as_posix()
             for f in a.focus]
    files = collect(root, a.include, a.exclude)
    if not files:
        print("context-diet: no readable text files found", file=sys.stderr)
        return 1
    missing = [f for f in focus if f not in files]
    for f in missing:
        print(f"context-diet: --focus {f}: not found (or binary/ignored)", file=sys.stderr)

    ranked = rank(root, files, a.task, focus=focus, use_git=not a.no_git)
    pack = build(ranked, a.budget, a.task, min_score=a.min_score, skeleton_only=a.skeleton)
    fmt = "plan" if a.plan else a.format
    text = RENDERERS[fmt](pack, {p: f.lang for p, f in files.items()})

    total = sum(f.tokens for f in files.values())
    summary = (f"context-diet: {len(files)} files (~{total:,} tokens) -> {len(pack.by_mode('full'))} full, "
               f"{len(pack.by_mode('skeleton'))} outline, {len(pack.by_mode('listed'))} listed, ~{pack.used:,}/{a.budget:,} tokens")
    if a.output:
        Path(a.output).write_text(text, encoding="utf-8")
        print(summary, file=sys.stderr)
    else:
        sys.stdout.write(text)
        if sys.stderr.isatty():
            print(summary, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
