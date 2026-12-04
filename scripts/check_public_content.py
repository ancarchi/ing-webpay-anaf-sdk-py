"""Reject confidential references and accidentally committed credentials.

The scanner operates only on public source documents and synthetic fixtures.
Sensitive identifiers are stored as non-reversible fingerprints.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "dist", "build"}
TEXT_EXTENSIONS = {".py", ".toml", ".md", ".yml", ".yaml", ".json", ".txt", ".cjs", ".mjs", ".js", ".sql", ".in"}
BLOCKED_HASHES = frozenset(["6372826b9be7c611c0a8e3c0184c908c84d18d58690cb63e42c58979e168b5c5","026447f259d3974a6aadaa2c03a0c63f51af56504000932f2afc3dce04ae2372","3f81079e71c8dc56002b6dd54c443e8c4e89f6cce8b4afd5a49ab3382a044a07","d8939933ee759548db51b7fbbb36134ef24b7917349f919ab879d2650acc34f8","a90833a38bd021a165c69016021240baf90bfc07391192ea2f3654099012200c","3bd46f16cf41f55abebd472e04bb45bc64b357f61a06f56352f5c8b117e4d999","b237aff6b7126b959eec7f6af255a6356e85b5238e7ab2e305979178022659be","350cb9c5ab2ac384cd44992208734e6c526be8bbc366d7abc48c12a571fc182c","ffb99f972ba824bf3ab611f85c9ac48ebab3ffed74b43789da0c86291f807fc7","65f07a68a8d4b95cb42dcc71e8b00c58d95a6bba2f2326eae70a0cb847a465f3","9a409d01ca77b7196dc0729f753976b152cb910e0ab47e2d6d0f894bdbfaebd2","6def4825882c2dca158f975c51be41faa993af1c53f501acf6a9b46d473e82ea","054575e105cfa4c91d2899339ed13109de956f008888465c455ea8774a30bbcb","7f4277eefe2d1cf2608c50438403e6fd61f23e6f810949a0d03a1e3200895677","6141696043853c80b2297aae466a2310dc731968cec1728f5741502dd8f49e91"])
BLOCKED_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{28,}\b"),
    re.compile(r"\bsk_live_[A-Za-z0-9]{10,}\b"),
    re.compile(r"(?i)https?://github\.com/[A-Za-z0-9_-]+/(?!ing-webpay-anaf-sdk-py\b)[A-Za-z0-9_.-]+"),
    re.compile(r"/root/[A-Za-z0-9_-]+/"),
    re.compile(r"/home/[A-Za-z0-9_-]+/"),
)


def inspect_file(path: Path) -> list[str]:
    """Inspect a text file without sending any contents to a remote service.

    Args:
        path: A file inside the repository.

    Returns:
        Generic violations that do not reproduce sensitive source content.
    """
    content = path.read_text(encoding="utf-8")
    labels = re.findall(r"[a-z][a-z0-9_-]*", content.lower())
    found = [
        "non-public source identifier"
        for label in labels
        if hashlib.sha256(label.encode("utf-8")).hexdigest() in BLOCKED_HASHES
    ]
    found.extend("credential or private-reference pattern" for p in BLOCKED_PATTERNS if p.search(content))
    return sorted(set(found))


def main() -> int:
    """Return failure if any committed public-facing file violates policy."""
    failures = 0
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if path.suffix not in TEXT_EXTENSIONS or path.name == "LICENSE":
            continue
        for reason in inspect_file(path):
            failures += 1
            print(f"BLOCKED: {path.relative_to(ROOT)}: {reason}", file=sys.stderr)
    if failures:
        return 1
    print("Public-content privacy gate PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
