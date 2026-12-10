"""Fill a token budget from a ranked list.

Greedy, but not naive. Walk files in score order:
  - the full file goes in if it fits;
  - otherwise its skeleton goes in if that fits and the file scored well
    enough to be worth an outline;
  - otherwise it's listed by name only (cheap, and tells the agent it exists).
Files below `min_score` are only listed. A directory tree of what was left out
is cheap and stops the agent from assuming a file doesn't exist.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from .files import estimate_tokens
from .rank import Scored
from .skeleton import skeleton

OVERHEAD = 12  # tokens per file header/fence


@dataclass
class Entry:
    path: str
    mode: str  # full | skeleton | listed
    tokens: int
    score: float
    body: str = ""
    reasons: list[str] = field(default_factory=list)


@dataclass
class Pack:
    task: str
    budget: int
    entries: list[Entry]

    @property
    def used(self) -> int:
        return sum(e.tokens for e in self.entries)

    def by_mode(self, mode: str) -> list[Entry]:
        return [e for e in self.entries if e.mode == mode]


def build(ranked: list[Scored], budget: int, task: str = "", min_score: float = 0.05, skeleton_only: bool = False,
          max_listed: int = 200, full_share: float = 0.4) -> Pack:
    """`full_share` caps how much of the budget whole files may take, so one
    huge relevant file can't crowd out the outlines of the next twenty."""
    entries: list[Entry] = []
    left = budget
    full_left = int(budget * full_share)
    listed: list[Scored] = []
    for s in ranked:
        f = s.file
        if s.score < min_score:
            listed.append(s)
            continue
        if not skeleton_only:
            cost = f.tokens + OVERHEAD
            if cost <= left and (cost <= full_left or s.score >= 1.0):  # --focus files always go in whole if they fit
                entries.append(Entry(f.path, "full", cost, s.score, f.text, s.reasons))
                left -= cost
                full_left -= cost
                continue
        sk = skeleton(f.text, f.lang)
        cost = estimate_tokens(sk) + OVERHEAD
        if cost <= left and (cost < f.tokens + OVERHEAD or skeleton_only):
            entries.append(Entry(f.path, "skeleton", cost, s.score, sk, s.reasons))
            left -= cost
            continue
        listed.append(s)
    # Spend what's left: upgrade the best outlines to whole files, in rank order.
    if not skeleton_only:
        texts = {s.file.path: s.file for s in ranked}
        for e in entries:
            if e.mode != "skeleton":
                continue
            f = texts[e.path]
            extra = f.tokens + OVERHEAD - e.tokens
            if extra <= left:
                e.mode, e.body, e.tokens = "full", f.text, f.tokens + OVERHEAD
                left -= extra
    for s in listed[:max_listed]:
        cost = estimate_tokens(s.file.path) + 2
        if cost > left:
            break
        entries.append(Entry(s.file.path, "listed", cost, s.score, "", s.reasons))
        left -= cost
    return Pack(task, budget, entries)


# ---------------------------------------------------------------- rendering

FENCE_LANG = {"python": "python", "ts": "ts", "js": "js", "go": "go", "rust": "rust", "java": "java", "kotlin": "kotlin",
              "ruby": "ruby", "php": "php", "csharp": "csharp", "swift": "swift", "c": "c", "cpp": "cpp", "markdown": "md",
              "toml": "toml", "yaml": "yaml", "json": "json", "sql": "sql", "shell": "sh", "css": "css", "html": "html"}


def _fence(body: str) -> str:
    n = 3
    while "`" * n in body:
        n += 1
    return "`" * n


def render_markdown(p: Pack, langs: dict[str, str]) -> str:
    out = []
    if p.task:
        out.append(f"# Context for: {p.task}\n")
    out.append(f"{len(p.by_mode('full'))} full files, {len(p.by_mode('skeleton'))} outlines, "
               f"{len(p.by_mode('listed'))} listed by name. ~{p.used:,} of {p.budget:,} tokens.\n")
    for e in p.entries:
        if e.mode == "listed":
            continue
        f = _fence(e.body)
        note = " (outline: bodies elided)" if e.mode == "skeleton" else ""
        out.append(f"## {e.path}{note}\n\n{f}{FENCE_LANG.get(langs.get(e.path, ''), '')}\n{e.body.rstrip()}\n{f}\n")
    rest = [e.path for e in p.by_mode("listed")]
    if rest:
        out.append("## Other files (not included)\n\n" + "\n".join(f"- {r}" for r in rest) + "\n")
    return "\n".join(out)


def render_xml(p: Pack, langs: dict[str, str]) -> str:
    """The <documents> layout Anthropic's long-context guidance recommends."""
    out = ["<documents>"]
    i = 0
    for e in p.entries:
        if e.mode == "listed":
            continue
        i += 1
        out.append(f'<document index="{i}">\n<source>{escape(e.path)}</source>\n<mode>{e.mode}</mode>\n'
                   f"<document_content>\n{escape(e.body.rstrip())}\n</document_content>\n</document>")
    out.append("</documents>")
    rest = [e.path for e in p.by_mode("listed")]
    if rest:
        out.append("<other_files>\n" + "\n".join(escape(r) for r in rest) + "\n</other_files>")
    if p.task:
        out.append(f"<task>{escape(p.task)}</task>")
    return "\n".join(out) + "\n"


def render_json(p: Pack, langs: dict[str, str]) -> str:
    return json.dumps({"task": p.task, "budget": p.budget, "used": p.used,
                       "files": [{"path": e.path, "mode": e.mode, "tokens": e.tokens, "score": round(e.score, 4),
                                  "reasons": e.reasons, "content": e.body} for e in p.entries]}, indent=2) + "\n"


def render_plan(p: Pack, langs: dict[str, str]) -> str:
    rows = [f"{'mode':<9} {'tokens':>7} {'score':>6}  path / why"]
    for e in p.entries:
        why = ("  - " + "; ".join(e.reasons)) if e.reasons else ""
        rows.append(f"{e.mode:<9} {e.tokens:>7,} {e.score:>6.3f}  {e.path}{why}")
    rows.append(f"\n~{p.used:,} / {p.budget:,} tokens")
    return "\n".join(rows) + "\n"


RENDERERS = {"markdown": render_markdown, "xml": render_xml, "json": render_json, "plan": render_plan}
