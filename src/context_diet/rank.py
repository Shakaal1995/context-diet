"""Scoring files for a task.

score = 0.45 * text relevance   (BM25 of task words against path + content,
                                 identifiers split on camelCase/snake_case,
                                 plus a file-name match bonus)
      + 0.20 * graph proximity  (personalised PageRank on the import graph,
                                 seeded from the most relevant files and any
                                 --focus files, edges in both directions)
      + 0.30 * git signal       (recently changed, and changed together with
                                 the seed files)
      + 0.05 * role prior       (README / entry points / config up, tests and
                                 fixtures down unless the task is about tests)

Every component is normalised to 0..1 first, and every file keeps a list of
reasons so `--explain` can show why it's in the pack.
"""

from __future__ import annotations

import math
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .files import SourceFile

WEIGHTS = {"text": 0.45, "graph": 0.20, "git": 0.30, "prior": 0.05}
_STOP = set("""a an the and or of to in on for with from by is are be it this that these those as at into how what why when where which
fix add make change update use using should would could can do does not no new please implement bug issue error support file code
doesn don isn aren wasn won can cannot shouldn wouldn ll ve re""".split())


def words(s: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return [w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 1]


def stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes", "zes")):
        return w[:-2]
    for suf in ("ations", "ation", "ings", "ing", "ed", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3 and not w.endswith("ss"):
            return w[: -len(suf)]
    return w


@dataclass
class Scored:
    file: SourceFile
    score: float = 0.0
    parts: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


def _norm(d: dict[str, float]) -> dict[str, float]:
    m = max(d.values(), default=0.0)
    return {k: (v / m if m > 0 else 0.0) for k, v in d.items()}


def text_scores(files: dict[str, SourceFile], task: str) -> tuple[dict[str, float], dict[str, list[str]]]:
    q = [t for t in (stem(w) for w in words(task) if w not in _STOP) if t not in _STOP]
    if not q:
        return {p: 0.0 for p in files}, {}
    docs = {}
    for p, f in files.items():
        name_terms = {stem(w) for w in words(p.rsplit("/", 1)[-1].rsplit(".", 1)[0])}
        dir_terms = {stem(w) for w in words(p.rsplit("/", 1)[0])} if "/" in p else set()
        body = [stem(w) for w in words(f.text[:60_000])]
        # a query word in the file name is strong evidence, in a directory name a bit less
        docs[p] = Counter(body) + Counter({t: 3 for t in dir_terms}) + Counter({t: 8 for t in name_terms})
    n = len(docs)
    avg = sum(sum(c.values()) for c in docs.values()) / n
    df = Counter(t for c in docs.values() for t in c)
    out, hits = {}, {}
    qset = Counter(q)
    for p, c in docs.items():
        dl = sum(c.values())
        s = 0.0
        matched = []
        for t, qn in qset.items():
            if t not in c:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += qn * idf * c[t] * 2.2 / (c[t] + 1.2 * (0.25 + 0.75 * dl / avg))
            matched.append(t)
        out[p] = s
        if matched:
            hits[p] = matched
    return out, hits


def name_match(path: str, q: set[str]) -> float:
    """Share of the task's words that appear in the file name. BM25 saturates,
    so a file literally named after the thing you asked about needs this on top."""
    if not q:
        return 0.0
    name = {stem(w) for w in words(path.rsplit("/", 1)[-1].rsplit(".", 1)[0])}
    return len(q & name) / len(q)


def pagerank(files: dict[str, SourceFile], seeds: dict[str, float], damping: float = 0.75, iters: int = 30) -> dict[str, float]:
    if not seeds:
        return {p: 0.0 for p in files}
    nbrs: dict[str, set[str]] = defaultdict(set)
    for p, f in files.items():
        for q in f.imports:
            if q in files:
                nbrs[p].add(q)
                nbrs[q].add(p)  # used-by matters as much as uses
    total = sum(seeds.values())
    pers = {p: seeds.get(p, 0.0) / total for p in files}
    r = dict(pers)
    for _ in range(iters):
        nxt = {p: (1 - damping) * pers[p] for p in files}
        dangling = 0.0
        for p, v in r.items():
            out = nbrs.get(p)
            if out:
                share = damping * v / len(out)
                for q in out:
                    nxt[q] += share
            else:
                dangling += v  # no links: hand the mass back to the seeds
        if dangling:
            for p in files:
                nxt[p] += damping * dangling * pers[p]
        r = nxt
    return r


_CHANGELOG = re.compile(r"(^|/)(changelog|changes|history|news|releases?)(\.\w+)?$", re.I)


def git_scores(root: Path, files: dict[str, SourceFile], seeds: list[str], commits: int = 300) -> dict[str, float]:
    try:
        p = subprocess.run(["git", "log", f"-n{commits}", "--name-only", "--format=tformat:@@%n"], cwd=root, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return {}
    if p.returncode != 0:
        return {}
    recency: dict[str, float] = defaultdict(float)
    co: dict[str, float] = defaultdict(float)
    seed_set = set(seeds)
    for i, block in enumerate(p.stdout.split("@@")):
        changed = [ln.strip() for ln in block.splitlines() if ln.strip() in files and not _CHANGELOG.search(ln.strip())]
        if not changed:
            continue
        w = 1.0 / (1 + i / 20)  # newer commits count more
        for f in changed:
            recency[f] += w
        if seed_set & set(changed) and len(changed) < 30:
            for f in changed:
                if f not in seed_set:
                    co[f] += w
    rn, cn = _norm(recency), _norm(co)
    return {f: 0.4 * rn.get(f, 0) + 0.6 * cn.get(f, 0) for f in files}


def prior(path: str, task: str) -> float:
    name = path.rsplit("/", 1)[-1].lower()
    t = task.lower()
    testy = any(w in t for w in ("test", "spec", "flaky", "coverage", "fixture"))
    if re.search(r"(^|/)(tests?|__tests__|spec|fixtures?|testdata|e2e)/|(_test|\.test|\.spec|test_)\w*\.", path.lower()):
        return 0.8 if testy else 0.15
    if re.match(r"(changelog|changes|history|news|releases?)(\.\w+)?$", name):
        return 0.02  # long, touched by every commit, rarely what the task is about
    if name in ("readme.md", "agents.md", "claude.md", "architecture.md"):
        return 0.7
    if name in ("package.json", "pyproject.toml", "go.mod", "cargo.toml", "tsconfig.json", "dockerfile", "makefile"):
        return 0.7
    if re.match(r"(main|index|app|server|cli|__main__|mod|lib)\.\w+$", name):
        return 0.75
    if any(seg in path.lower() for seg in ("/migrations/", "/generated/", "/gen/", ".generated.", "/__snapshots__/")):
        return 0.1
    if path.endswith((".md", ".txt")):
        return 0.35
    return 0.5


def rank(root: Path, files: dict[str, SourceFile], task: str, focus: list[str] | None = None, use_git: bool = True) -> list[Scored]:
    focus = [f for f in (focus or []) if f in files]
    raw_text, hits = text_scores(files, task)
    bm25 = _norm(raw_text)
    q = {t for t in (stem(w) for w in words(task) if w not in _STOP) if t not in _STOP}
    text = {p: 0.8 * bm25.get(p, 0.0) + 0.2 * name_match(p, q) for p in files}
    top = sorted(text.items(), key=lambda kv: -kv[1])[:8]
    seeds = {p: s for p, s in top if s > 0.15}
    for f in focus:
        seeds[f] = max(seeds.get(f, 0), 2.0)
    graph = _norm({p: v for p, v in pagerank(files, seeds).items()})
    gits = git_scores(root, files, list(seeds)) if use_git else {}
    out = []
    for p, f in files.items():
        parts = {"text": text.get(p, 0.0), "graph": graph.get(p, 0.0), "git": gits.get(p, 0.0), "prior": prior(p, task)}
        sc = Scored(f, sum(WEIGHTS[k] * v for k, v in parts.items()), parts)
        if p in focus:
            sc.score += 1.0
            sc.reasons.append("named with --focus")
        if p in hits:
            sc.reasons.append("mentions " + ", ".join(hits[p][:5]))
        linked = [s for s in seeds if s in f.imports or p in files[s].imports]
        if linked and p not in seeds:
            sc.reasons.append("imports/imported by " + ", ".join(sorted(linked)[:3]))
        if parts["git"] > 0.3:
            sc.reasons.append("changed recently / together with the top files")
        out.append(sc)
    out.sort(key=lambda s: (-s.score, s.file.path))
    return out
