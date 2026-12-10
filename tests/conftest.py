import subprocess
import textwrap
from pathlib import Path

import pytest

FILES = {
    "README.md": "# Shop\n\nA tiny shop backend. Payments go through `billing/`.\n",
    "pyproject.toml": "[project]\nname = 'shop'\n",
    "shop/__init__.py": "",
    "shop/app.py": """
        from shop.billing.invoice import make_invoice
        from shop.catalog import find_product

        def checkout(cart):
            items = [find_product(sku) for sku in cart]
            return make_invoice(items)
    """,
    "shop/catalog.py": """
        PRODUCTS = {"a1": ("Mug", 300), "b2": ("Lamp", 2500)}

        def find_product(sku):
            \"\"\"Look up a product by SKU.\"\"\"
            return PRODUCTS[sku]
    """,
    "shop/billing/__init__.py": "",
    "shop/billing/invoice.py": """
        from .tax import tax_for

        class Invoice:
            \"\"\"An invoice with line items and tax.\"\"\"

            def __init__(self, lines):
                self.lines = lines

            def total(self):
                subtotal = sum(price for _, price in self.lines)
                return subtotal + tax_for(subtotal)

        def make_invoice(items):
            return Invoice(items)
    """,
    "shop/billing/tax.py": """
        RATE = 0.18

        def tax_for(amount):
            \"\"\"Tax on an amount, rounded to the nearest cent.\"\"\"
            return round(amount * RATE)
    """,
    "shop/emails.py": """
        def welcome_email(name):
            return f"Hello {name}, welcome to the shop"
    """,
    "tests/test_tax.py": """
        from shop.billing.tax import tax_for

        def test_tax():
            assert tax_for(100) == 18
    """,
    "web/src/api.ts": "import { formatPrice } from './format'\nexport async function getInvoice(id: string) { return fetch(`/invoice/${id}`) }\n",
    "web/src/format.ts": "export function formatPrice(cents: number): string {\n  return (cents / 100).toFixed(2)\n}\n",
    "logo.png": b"\x89PNG\r\n\x1a\n\x00\x00binary",
    "package-lock.json": "{}",
}


def _write(root: Path, files: dict) -> None:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            p.write_bytes(body)
        else:
            p.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.com", "HOME": str(root), "PATH": __import__("os").environ.get("PATH", "")})


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _write(tmp_path, FILES)
    return tmp_path


@pytest.fixture
def git_repo(repo: Path) -> Path:
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    # later commit touching invoice + emails together
    (repo / "shop/billing/invoice.py").write_text((repo / "shop/billing/invoice.py").read_text() + "\n# note\n")
    (repo / "shop/emails.py").write_text((repo / "shop/emails.py").read_text() + "\n# note\n")
    _git(repo, "commit", "-qam", "invoice emails")
    return repo
