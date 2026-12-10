"""How often does the pack contain the files a real commit changed?

For each of the last N commits in a repo (non-merge, touching 1-8 source
files), check out its parent, use the commit subject as the task, build a
pack, and count how many of the files the commit actually modified are in
it (full or outline). Files the commit created are ignored: they didn't
exist yet.

Compared against two baselines at the same budget:
  - "path order": whole files in alphabetical order until the budget runs
    out, which is what a repo-to-prompt dump cut off at the budget gives you;
  - "text only": BM25 on the task with no import graph, git or priors.

Three numbers per method: share of changed files in the top 10 of the
ranking, share packed as full text, share packed as full text or outline.

    python bench/recall_bench.py /path/to/repo --commits 40 --budget 32k
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from context_diet.cli import collect, parse_budget  # noqa: E402
from context_diet.pack import build  # noqa: E402
from context_diet.rank import Scored, rank, text_scores  # noqa: E402

CODE = (".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".rb", ".kt", ".cs", ".php", ".swift", ".c", ".cpp", ".h")


def git(cwd: Path, *a: str) -> str:
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout


def commits(repo: Path, n: int) -> list[tuple[str, str, list[str]]]:
    out = []
    log = git(repo, "log", "--no-merges", "-n", str(n * 6), "--format=tformat:@@%H%x09%s", "--name-status", "--diff-filter=AMD")
    for block in log.split("@@")[1:]:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        sha, subject = lines[0].split("\t", 1)
        modified = [ln.split("\t", 1)[1] for ln in lines[1:] if ln.startswith("M\t") and ln.endswith(CODE)]
        touched_code = [ln for ln in lines[1:] if ln.split("\t")[-1].endswith(CODE)]
        if 1 <= len(modified) and len(touched_code) <= 8 and not any(t in subject.lower() for t in ("bump", "release", "format", "lint", "typo")):
            out.append((sha, subject, modified))
        if len(out) >= n:
            break
    return out


def by_path(files) -> list[Scored]:
    return [Scored(f, 0.5) for _, f in sorted(files.items())]


def text_only(files, task) -> list[Scored]:
    t, _ = text_scores(files, task)
    m = max(t.values(), default=0) or 1
    return sorted((Scored(f, t[p] / m) for p, f in files.items()), key=lambda s: (-s.score, s.file.path))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--commits", type=int, default=40)
    ap.add_argument("--budget", type=parse_budget, default=parse_budget("32k"))
    ap.add_argument("--min-score", type=float, default=0.05)
    ap.add_argument("--full-share", type=float, default=0.4, help="see pack.build")
    a = ap.parse_args()
    repo = Path(a.repo).resolve()
    rows = {"context-diet": [0, 0, 0, 0], "text only": [0, 0, 0, 0], "path order": [0, 0, 0, 0]}
    total_tokens = []
    tmp = Path(tempfile.mkdtemp())
    try:
        cs = commits(repo, a.commits)
        for i, (sha, subject, modified) in enumerate(cs):
            wt = tmp / f"w{i}"
            git(repo, "worktree", "add", "-q", "--detach", str(wt), f"{sha}^")
            try:
                files = collect(wt, [], [])
                total_tokens.append(sum(f.tokens for f in files.values()))
                want = [m for m in modified if m in files]
                if not want:
                    continue
                for name, ranked, min_score in (("context-diet", rank(wt, files, subject), a.min_score),
                                                ("text only", text_only(files, subject), 0.0),
                                                ("path order", by_path(files), 0.0)):
                    if name == "path order":  # a dump cut off at the budget: whole files, no outlines
                        left = a.budget
                        keep = []
                        for s in ranked:
                            c = s.file.tokens + 12
                            if c > left:
                                break
                            keep.append(s.file.path)
                            left -= c
                        got = full = set(keep)
                        rows[name][0] += sum(1 for m in want if m in got)
                        rows[name][1] += len(want)
                        rows[name][2] += sum(1 for m in want if m in full)
                        continue
                    p = build(ranked, a.budget, subject, min_score=min_score, full_share=a.full_share)
                    got = {e.path for e in p.entries if e.mode in ("full", "skeleton")}
                    full = {e.path for e in p.by_mode("full")}
                    rows[name][0] += sum(1 for m in want if m in got)
                    rows[name][1] += len(want)
                    rows[name][2] += sum(1 for m in want if m in full)
                    top10 = {s.file.path for s in ranked[:10]}
                    rows[name][3] += sum(1 for m in want if m in top10)
            finally:
                git(repo, "worktree", "remove", "--force", str(wt))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    avg = sum(total_tokens) // max(1, len(total_tokens))
    print(f"{repo.name}: {len(cs)} commits, repo ~{avg:,} tokens, budget {a.budget:,}")
    print(f"  {'':<13} {'top 10':>8} {'in full':>8} {'full/outline':>13}")
    for name, (hit, n, full, top) in rows.items():
        top_s = "-" if name == "path order" else f"{top / max(1, n):.0%}"
        print(f"  {name:<13} {top_s:>8} {full / max(1, n):>8.0%} {hit / max(1, n):>13.0%}   ({n} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
