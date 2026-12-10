# context-diet

Give your coding agent the files that matter for the task, not the whole repo.

`context-diet` ranks every file in a repository against a task description and
packs the best ones into a token budget. Whole files come first. After that it
adds outlines (signatures and docstrings, with the bodies cut), and the rest
are listed by name. The result is Markdown or XML that you paste into Claude,
Gemini, ChatGPT or Cursor, or pipe into an agent.

```console
$ context-diet "retry doesn't respect the Retry-After header" --budget 24k --plan
mode       tokens  score  path / why
skeleton    1,765  0.667  source/core/Ky.ts  - mentions retry, after, header; imports/imported by source/core/const...
skeleton      396  0.647  test/retry.ts  - mentions retry, respect, after, header
full        2,304  0.604  source/core/constants.ts  - mentions retry, respect, after, header
full        5,750  0.603  source/types/options.ts  - mentions retry, after, header; imports/imported by source/core...
full        1,250  0.574  source/types/retry.ts  - mentions retry, respect, after, header
skeleton      606  0.543  readme.md  - mentions retry, respect, after, header
full        1,727  0.508  source/types/ky.ts  - mentions retry, respect, after, header
...
~23,995 / 24,000 tokens
```

That's from inside [ky](https://github.com/sindresorhus/ky). Remove `--plan` to get the packed context itself.

## Why not just dump the repo?

Tools like repomix and gitingest are good at turning a repo into one big
prompt. Once the repo is larger than the context window, or larger than the
part of it the model actually pays attention to, you have to choose what to
leave out. Most people leave things out in path order or by hand.
`context-diet` makes that choice for you, and shows you why.

## Install

```console
pipx install git+https://github.com/Shakaal1995/context-diet
```

Python 3.11+ is required. There are no dependencies. If `tiktoken` happens to
be installed it is used for token counts; otherwise a heuristic within about
10% is used.

## Usage

```console
context-diet "TASK" [-C repo] [--budget 32k] [--format markdown|xml|json] [--plan]
```

| option | what it does |
|---|---|
| `-b, --budget 32k` | token budget (`16k`, `120000`, `1m`) |
| `-f, --focus PATH` | always include this file, and pull its imports/importers up. Repeatable |
| `-i, --include GLOB` / `-x, --exclude GLOB` | limit which paths are considered |
| `--format xml` | `<documents>` layout, the one Anthropic recommends for long context |
| `--format json` | paths, modes, scores, reasons and content, for scripts |
| `--plan` | the table above, without the content |
| `--skeleton` | outlines only. Good for "explain the architecture" tasks |
| `--min-score 0.05` | files below this are only listed by name |
| `--no-git` | ignore git history |
| `-o FILE` | write to a file, with a one-line summary on stderr |

Some typical uses:

```console
# paste into a chat
context-diet "add pagination to the orders endpoint" | pbcopy        # macOS
context-diet "add pagination to the orders endpoint" | clip          # Windows

# start from the file you already know about
context-diet "why is this slow" -f src/db/query.ts --budget 16k

# feed a CLI agent
context-diet "fix the flaky upload test" --format xml -o ctx.xml
gemini -p "$(cat ctx.xml)

Fix the flaky upload test."
```

## How files are ranked

Each file gets four scores. Each score is normalised to 0..1 before it is
combined.

| signal | weight | what it is |
|---|---|---|
| text | 0.45 | BM25 of the task words against the file's content and path (a word in the file name counts 8x, in a directory name 3x), plus a bonus for the share of task words that appear in the file name. Identifiers are split on camelCase and snake_case and lightly stemmed, so `RetryAfterHeader` matches "retry after header" |
| graph | 0.20 | personalised PageRank on the import graph, seeded from the best text matches and any `--focus` files. Edges go both ways: a file's callers matter as much as what it calls |
| git | 0.30 | how recently the file changed, and how often it changed in the same commit as the seed files |
| prior | 0.05 | small nudges: README and entry points up; tests, fixtures, generated code and changelogs down (tests go back up when the task mentions tests) |

Imports are resolved for Python (absolute, relative and `src/` layouts),
TypeScript/JavaScript (relative paths, `@/` aliases, `.js` imports that point
at `.ts`), Go (module-local packages) and Rust (`mod` and `use crate::`).
Other languages still get the text, git and prior signals.

Packing is greedy in score order. Whole files may use up to 40% of the
budget, so one huge relevant file can't push out the outlines of the next
twenty. After that, outlines are added. Whatever budget is left at the end
turns the best outlines back into whole files. Python outlines are built from the
AST. Other languages use a brace-aware line filter that keeps declarations,
class and struct members, and doc comments. Anything still left over is listed
by name, so the model knows the file exists.

Lock files, binaries, minified bundles, files over 400 KB and everything
ignored by git are skipped.

## Does it pick the right files?

`bench/recall_bench.py` replays real commits. For each one it checks out the
parent commit, uses the commit subject as the task, builds a 32k pack, and
checks whether the files that the commit modified made it in. It compares
three things:

- context-diet
- BM25 alone ("text only")
- filling the budget in path order, which is roughly what a truncated repo
  dump gives you

The last 40 qualifying commits of each repo, December 2026:

| repo (size) | method | in top 10 | in full | full or outline |
|---|---|---:|---:|---:|
| click (~284k tokens) | context-diet | **68%** | **31%** | **70%** |
| | text only | 53% | 29% | 66% |
| | path order | - | 0% | 0% |
| httpx (~215k) | context-diet | **63%** | 38% | **85%** |
| | text only | 53% | **40%** | 82% |
| | path order | - | 0% | 0% |
| ky (~325k) | context-diet | **64%** | **49%** | 94% |
| | text only | 50% | 36% | **98%** |
| | path order | - | 0% | 0% |
| typer (~348k)\* | context-diet | **52%** | **45%** | **83%** |
| | text only | 45% | 36% | 76% |
| | path order | - | 0% | 0% |
| execa (~505k)\* | context-diet | **38%** | **41%** | **86%** |
| | text only | 33% | 38% | 81% |
| | path order | - | 0% | 0% |

\* The weights were tuned on click, httpx and ky. typer and execa were held
out and only run once, after tuning.

What the numbers say:

- The ranking beats BM25 alone on every repo, including the two held out.
  Most of the gain comes from git co-change and from matching file names. The
  import graph helps less than you might expect.
- Whether a file gets in as full text depends mostly on budget arithmetic. A
  10k-token file needs a third of a 32k budget. On httpx, plain BM25 happens
  to pick files that fit together better.
- Outlines are cheap, so most of the files a change touches are at least
  outlined. A dump cut off at 32k never reaches the source directory in any of
  these repos: `.github/`, `docs/` and friends come first alphabetically.
- Commit subjects are a harsh stand-in for a task ("Version 0.28.0", "Upgrade
  mypy"). A real task description does better. If you already know one
  relevant file, `--focus` helps more than anything else.

Run it on your own repo:

```console
python bench/recall_bench.py /path/to/repo --commits 40 --budget 32k
```

## Limits

- It doesn't use embeddings or a language model. That is deliberate: it is
  fast (under half a second on a 300k-token repo), deterministic, and works
  offline. The cost is that it doesn't know "auth" and "login" are related
  unless the code says so.
- Import resolution is pattern-based outside Python. Dynamic imports, Go
  `replace` directives and Rust workspace paths are not followed.
- Token counts are estimates unless `tiktoken` is installed.

## Development

```console
pip install -e ".[dev]"
pytest
ruff check .
```

## License

MIT. See [LICENSE](LICENSE). If you use it in something public, a link back
is appreciated.

If this saved you some tokens, a star or a follow is appreciated.
