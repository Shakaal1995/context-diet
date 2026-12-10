import argparse
import json
from pathlib import Path

import pytest

from context_diet.cli import collect, main, parse_budget
from context_diet.files import _ignored, estimate_tokens, list_files
from context_diet.pack import build
from context_diet.rank import pagerank, prior, rank, stem, words
from context_diet.skeleton import skeleton


def files_of(root: Path):
    return collect(root, [], [])


# ------------------------------------------------------------------ files

def test_skips_binary_and_lockfiles(repo):
    fs = files_of(repo)
    assert "logo.png" not in fs
    assert "package-lock.json" not in fs
    assert "shop/app.py" in fs


def test_gitignore_respected_without_git(repo):
    (repo / ".gitignore").write_text("secret/\n*.log\n/top.txt\n")
    (repo / "secret").mkdir()
    (repo / "secret/key.py").write_text("X=1")
    (repo / "debug.log").write_text("x")
    (repo / "top.txt").write_text("x")
    (repo / "shop/top.txt").write_text("x")
    got = list_files(repo)
    assert "secret/key.py" not in got and "debug.log" not in got and "top.txt" not in got
    assert "shop/top.txt" in got


def test_ignored_patterns():
    assert _ignored("a/b/c.pyc", ["*.pyc"])
    assert _ignored("build/x.js", ["build/"])
    assert not _ignored("src/build.py", ["/build"])


def test_list_files_uses_git(git_repo):
    (git_repo / ".gitignore").write_text("ignored.py\n")
    (git_repo / "ignored.py").write_text("x=1")
    (git_repo / "untracked.py").write_text("y=1")
    got = list_files(git_repo)
    assert "untracked.py" in got and "ignored.py" not in got


def test_large_files_skipped(repo):
    (repo / "big.py").write_text("x = 1\n" * 100_000)
    assert "big.py" not in files_of(repo)


def test_python_imports_resolved(repo):
    fs = files_of(repo)
    assert set(fs["shop/app.py"].imports) == {"shop/billing/invoice.py", "shop/catalog.py"}
    assert fs["shop/billing/invoice.py"].imports == ["shop/billing/tax.py"]  # relative import
    assert fs["tests/test_tax.py"].imports == ["shop/billing/tax.py"]


def test_ts_imports_resolved(repo):
    fs = files_of(repo)
    assert fs["web/src/api.ts"].imports == ["web/src/format.ts"]


def test_ts_js_extension_maps_to_ts(repo):
    (repo / "web/src/b.ts").write_text("import { formatPrice } from './format.js'\n")
    assert files_of(repo)["web/src/b.ts"].imports == ["web/src/format.ts"]


def test_src_layout_python(tmp_path):
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "src/pkg/__init__.py").write_text("")
    (tmp_path / "src/pkg/a.py").write_text("from pkg import b\n")
    (tmp_path / "src/pkg/b.py").write_text("X = 1\n")
    fs = files_of(tmp_path)
    assert "src/pkg/b.py" in fs["src/pkg/a.py"].imports or "src/pkg/__init__.py" in fs["src/pkg/a.py"].imports


def test_go_and_rust_imports(tmp_path):
    (tmp_path / "go.mod").write_text("module example.com/app\n")
    (tmp_path / "store").mkdir()
    (tmp_path / "store/store.go").write_text("package store\nfunc Get() {}\n")
    (tmp_path / "main.go").write_text('package main\nimport "example.com/app/store"\nfunc main() { store.Get() }\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text("mod parser;\nuse crate::parser::parse;\n")
    (tmp_path / "src/parser.rs").write_text("pub fn parse() {}\n")
    fs = files_of(tmp_path)
    assert fs["main.go"].imports == ["store/store.go"]
    assert fs["src/lib.rs"].imports == ["src/parser.rs"]


def test_syntax_error_python_still_loads(tmp_path):
    (tmp_path / "bad.py").write_text("def broken(:\nimport os\n")
    fs = files_of(tmp_path)
    assert "bad.py" in fs


def test_token_estimate_reasonable():
    text = "def add(a, b):\n    return a + b\n" * 50
    n = estimate_tokens(text)
    assert 300 < n < 1200


# ------------------------------------------------------------------ ranking

def test_words_split_identifiers():
    assert words("makeInvoice tax_for HTTPServer") == ["make", "invoice", "tax", "for", "http", "server"]


def test_stem():
    assert stem("invoices") == "invoice"
    assert stem("billing") == "bill"
    assert stem("taxes") == "tax"


def test_rank_finds_relevant_file(repo):
    fs = files_of(repo)
    top = [s.file.path for s in rank(repo, fs, "tax rounding is wrong on invoices", use_git=False)[:3]]
    assert "shop/billing/tax.py" in top
    assert "shop/billing/invoice.py" in top


def test_graph_pulls_in_neighbours(repo):
    fs = files_of(repo)
    r = {s.file.path: s for s in rank(repo, fs, "Invoice total", use_git=False)}
    # app.py never says "total" but imports invoice.py
    assert r["shop/app.py"].parts["graph"] > 0
    assert r["shop/app.py"].score > r["shop/emails.py"].score
    assert any("imported by" in x or "imports" in x for x in r["shop/billing/tax.py"].reasons + r["shop/app.py"].reasons)


def test_focus_forces_file_and_its_neighbours(repo):
    fs = files_of(repo)
    ranked = rank(repo, fs, "", focus=["shop/catalog.py"], use_git=False)
    assert ranked[0].file.path == "shop/catalog.py"
    assert "named with --focus" in ranked[0].reasons
    r = {s.file.path: s for s in ranked}
    assert r["shop/app.py"].parts["graph"] > r["shop/emails.py"].parts["graph"]


def test_empty_task_still_ranks(repo):
    ranked = rank(repo, files_of(repo), "", use_git=False)
    assert len(ranked) == len(files_of(repo))
    assert ranked[0].file.path in ("shop/app.py", "README.md")  # prior only


def test_tests_demoted_unless_task_is_about_tests():
    assert prior("tests/test_tax.py", "fix tax") < prior("shop/tax.py", "fix tax")
    assert prior("tests/test_tax.py", "the tax test is flaky") > prior("shop/tax.py", "the tax test is flaky")
    assert prior("web/src/api.test.ts", "x") < 0.5


def test_pagerank_mass_conserved(repo):
    fs = files_of(repo)
    pr = pagerank(fs, {"shop/app.py": 1.0})
    assert abs(sum(pr.values()) - 1.0) < 1e-6
    assert pagerank(fs, {}) == {p: 0.0 for p in fs}


def test_git_cochange_signal(git_repo):
    fs = files_of(git_repo)
    r = {s.file.path: s for s in rank(git_repo, fs, "invoice class", use_git=True)}
    assert r["shop/emails.py"].parts["git"] > r["shop/catalog.py"].parts["git"]


def test_no_git_dir_is_fine(repo):
    r = rank(repo, files_of(repo), "invoice", use_git=True)
    assert all(s.parts["git"] == 0 for s in r)


# ------------------------------------------------------------------ skeleton

def test_python_skeleton_keeps_signatures_drops_bodies(repo):
    text = (repo / "shop/billing/invoice.py").read_text()
    sk = skeleton(text, "python")
    assert "class Invoice:" in sk
    assert "def total(self):" in sk
    assert '"""An invoice with line items and tax."""' in sk
    assert "subtotal" not in sk
    assert "from .tax import tax_for" in sk
    assert len(sk) < len(text)


def test_python_skeleton_decorators_and_multiline_sig():
    src = 'import x\n\n@cache\ndef f(\n    a: int,\n    b: int,\n) -> int:\n    """Add."""\n    return a + b\n\nX = 3\n'
    sk = skeleton(src, "python")
    assert "@cache" in sk and "    a: int," in sk and ") -> int:" in sk and "return a + b" not in sk and "X = 3" in sk


def test_python_skeleton_one_liner():
    sk = skeleton("def f(): return 1\n", "python")
    assert "def f():" in sk and "return 1" not in sk


def test_ts_skeleton():
    src = "import { a } from './a'\nexport function f(x: number) {\n  const y = x * 2\n  return y\n}\nexport interface P {\n  id: string\n}\n"
    sk = skeleton(src, "ts")
    assert "export function f(x: number) { ... }" in sk
    assert "const y" not in sk
    assert "import { a }" in sk


def test_markdown_skeleton_headings_only():
    sk = skeleton("# A\ntext\n```\n# not a heading\n```\n## B\nmore\n", "markdown")
    assert sk == "# A\n## B\n"


def test_config_skeleton_truncates_long():
    sk = skeleton("\n".join(f"k{i} = {i}" for i in range(100)), "toml")
    assert "70 more lines" in sk


# ------------------------------------------------------------------ packing

def test_budget_never_exceeded(repo):
    fs = files_of(repo)
    ranked = rank(repo, fs, "invoice tax", use_git=False)
    for budget in (200, 300, 500, 1000, 5000):
        p = build(ranked, budget)
        assert p.used <= budget


def test_big_budget_includes_everything_relevant_in_full(repo):
    fs = files_of(repo)
    p = build(rank(repo, fs, "invoice tax", use_git=False), 100_000, min_score=0)
    assert {e.path for e in p.by_mode("full")} == set(fs)


def test_small_budget_falls_back_to_outlines(repo):
    fs = files_of(repo)
    ranked = rank(repo, fs, "invoice tax", use_git=False)
    need_full = sum(s.file.tokens + 12 for s in ranked if s.score >= 0.12)
    p = build(ranked, int(need_full * 0.6))
    assert p.by_mode("full")
    assert p.by_mode("skeleton") or p.by_mode("listed")


def test_skeleton_only_mode(repo):
    p = build(rank(repo, files_of(repo), "invoice", use_git=False), 50_000, skeleton_only=True)
    assert not p.by_mode("full")
    assert any(e.path == "shop/billing/invoice.py" for e in p.by_mode("skeleton"))


def test_low_score_files_only_listed(repo):
    p = build(rank(repo, files_of(repo), "invoice tax", use_git=False), 100_000, min_score=0.5)
    assert any(e.mode == "listed" for e in p.entries)


# ------------------------------------------------------------------ CLI

def test_parse_budget():
    assert parse_budget("32k") == 32_000
    assert parse_budget("1.5m") == 1_500_000
    assert parse_budget("120,000") == 120_000
    with pytest.raises(argparse.ArgumentTypeError):
        parse_budget("lots")
    with pytest.raises(argparse.ArgumentTypeError):
        parse_budget("10")


def test_cli_markdown(repo, capsys):
    assert main(["tax on invoices", "-C", str(repo), "--budget", "4k", "--no-git"]) == 0
    out = capsys.readouterr().out
    assert "# Context for: tax on invoices" in out
    assert "## shop/billing/tax.py" in out
    assert "```python" in out


def test_cli_xml_escapes(repo, capsys):
    (repo / "shop/html.py").write_text("T = '<b>&</b>'  # invoice\n")
    assert main(["invoice", "-C", str(repo), "--format", "xml", "--no-git"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("<documents>")
    assert "&lt;b&gt;&amp;&lt;/b&gt;" in out
    assert "<task>invoice</task>" in out


def test_cli_json(repo, capsys):
    assert main(["invoice", "-C", str(repo), "--format", "json", "--budget", "2k", "--no-git"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["used"] <= 2000
    assert {"path", "mode", "tokens", "score", "reasons", "content"} <= set(data["files"][0])


def test_cli_plan_shows_reasons(repo, capsys):
    assert main(["invoice tax", "-C", str(repo), "--plan", "--no-git"]) == 0
    out = capsys.readouterr().out
    assert "mentions" in out and "full" in out


def test_cli_focus_and_output_file(repo, tmp_path, capsys):
    out = tmp_path / "ctx.md"
    assert main(["", "-C", str(repo), "-f", "shop/emails.py", "-o", str(out), "--no-git", "-f", "nope.py"]) == 0
    assert "## shop/emails.py" in out.read_text()
    assert "nope.py: not found" in capsys.readouterr().err


def test_cli_include_exclude(repo, capsys):
    assert main(["price", "-C", str(repo), "-i", "web/*", "--plan", "--no-git"]) == 0
    out = capsys.readouterr().out
    assert "web/src/format.ts" in out and "shop/" not in out
    assert main(["price", "-C", str(repo), "-x", "web/*", "--plan", "--no-git"]) == 0
    assert "web/" not in capsys.readouterr().out


def test_cli_bad_root(tmp_path):
    assert main(["x", "-C", str(tmp_path / "missing")]) == 2
    assert main(["x", "-C", str(tmp_path)]) == 1


def test_fences_survive_backticks_in_content(repo, capsys):
    (repo / "NOTES.md").write_text("invoice notes\n```py\nx\n```\n")
    main(["invoice notes", "-C", str(repo), "--no-git"])
    assert "````md" in capsys.readouterr().out


def test_class_members_kept_and_braces_in_strings_ignored():
    src = 'export class S {\n  n = 1\n  m(x) {\n    return "}"\n  }\n  k() {\n    return 2\n  }\n}\nexport function after() {\n  return 3\n}\n'
    sk = skeleton(src, "ts")
    assert "  m(x) { ... }" in sk and "  k() { ... }" in sk and "  n = 1" in sk
    assert "export function after() { ... }" in sk
    assert "return" not in sk


def test_go_struct_fields_kept():
    sk = skeleton("type Config struct {\n\tName string\n}\n\nfunc (c *Config) Load() error {\n\treturn nil\n}\n", "go")
    assert "\tName string" in sk and "func (c *Config) Load() error { ... }" in sk and "return nil" not in sk


def test_leftover_budget_upgrades_outlines(repo):
    ranked = rank(repo, files_of(repo), "invoice tax", use_git=False)
    total = sum(s.file.tokens + 12 for s in ranked)
    p = build(ranked, total + 50, min_score=0, full_share=0.1)
    assert not p.by_mode("skeleton")  # everything fits, so the share cap shouldn't leave outlines behind
    assert p.used <= total + 50
