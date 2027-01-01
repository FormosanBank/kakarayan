"""Verify the assembled GitHub Pages tree and enforce its size budget."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from jsonschema.exceptions import ValidationError

from publisher.documents import validate_document
from publisher.verify_release import VerificationError


def verify_site(root: Path, *, total_limit: int, file_limit: int) -> dict[str, int]:
    root = root.resolve()
    required = (
        "index.html",
        "404.html",
        "manifest.webmanifest",
        "robots.txt",
        "sitemap.xml",
        "sw.js",
        "api/v1/meta.json",
    )
    for relative in required:
        if not (root / relative).is_file():
            raise VerificationError(f"Site output is missing {relative}")
    # GitHub Pages answers 404 for a page without its own file, and search engines drop it.
    sitemap = (root / "sitemap.xml").read_text(encoding="utf-8")
    pages = re.findall(r"<loc>https://[^/]+/[^/]+/([^<]*)</loc>", sitemap)
    if not pages:
        raise VerificationError("The sitemap lists no pages")
    for page in pages:
        if not (root / (f"{page}.html" if page else "index.html")).is_file():
            raise VerificationError(f"The sitemap lists a page without a file: {page}")
    files = [path for path in root.rglob("*") if path.is_file()]
    total = sum(path.stat().st_size for path in files)
    largest = max((path.stat().st_size for path in files), default=0)
    if total > total_limit:
        raise VerificationError(f"Site is {total} bytes, over the {total_limit}-byte budget")
    if largest > file_limit:
        raise VerificationError(
            f"Largest site file is {largest} bytes, over the {file_limit}-byte budget"
        )
    schema = Path(__file__).resolve().parents[1] / "schemas" / "static-api.schema.json"
    for path in (root / "api" / "v1").rglob("*.json"):
        try:
            validate_document(json.loads(path.read_text(encoding="utf-8")), schema)
        except (json.JSONDecodeError, ValidationError) as error:
            raise VerificationError(
                f"Static API response does not match its schema: {path.relative_to(root)}: {error}"
            ) from error
    return {"files": len(files), "bytes": total, "largest_file_bytes": largest}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", required=True, type=Path)
    parser.add_argument("--total-limit-mib", type=int, default=10)
    parser.add_argument("--file-limit-mib", type=int, default=2)
    args = parser.parse_args(argv)
    result = verify_site(
        args.site,
        total_limit=args.total_limit_mib * 1024 * 1024,
        file_limit=args.file_limit_mib * 1024 * 1024,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except VerificationError as error:
        raise SystemExit(f"site verification failed: {error}") from error
