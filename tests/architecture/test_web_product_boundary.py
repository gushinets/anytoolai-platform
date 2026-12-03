import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "apps/web-mirror/src"
IMPORT_PATH = re.compile(r"""(?:from\s+|import\s*\(\s*|import\s+)["'](\.[^"']+)["']""")


def test_shared_web_code_cannot_import_product_modules() -> None:
    products = ROOT / "products"
    product_dirs = {
        path for path in products.iterdir()
        if path.is_dir() and path.name not in {"runtime", "shared"}
    }
    shared_roots = [ROOT / "components", ROOT / "lib", products / "runtime", products / "shared"]
    offenders = []
    for root in shared_roots:
        for path in root.rglob("*.ts*"):
            for imported in IMPORT_PATH.findall(path.read_text(encoding="utf-8")):
                target = (path.parent / imported).resolve()
                if any(target.is_relative_to(product) for product in product_dirs):
                    offenders.append(f"{path.relative_to(ROOT)} -> {imported}")
    assert not offenders, offenders
