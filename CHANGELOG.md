# Changelog

## 0.1.0

First release.

- Ranking: BM25 on content and path, personalised PageRank over the import
  graph (Python, TS/JS, Go, Rust), git recency and co-change, small priors.
- Packing: whole files up to 40% of the budget, then outlines, then names;
  leftover budget upgrades outlines back to whole files.
- Outlines: AST-based for Python, brace-aware for C-like languages, headings
  for Markdown.
- Output as Markdown, `<documents>` XML, JSON, or a `--plan` table with reasons.
- `bench/recall_bench.py`: replays real commits to measure whether the
  changed files make it into the pack.
