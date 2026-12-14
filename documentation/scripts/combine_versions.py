#!/usr/bin/env python3
"""Combine the documentation/ trees of several releases into one Mintlify site.

The newest version goes at the site root, so its URLs do not change. Each older version
goes under its own folder (for example v5.1/) and shows in the version picker.

Usage:
  python combine_versions.py <versions_dir> <out_dir>

<versions_dir> holds one documentation/ tree per release, in folders named vX.Y.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

VERSION_DIR = re.compile(r"^v\d+\.\d+$")
SPEC = "developers/api_reference/openapi.json"
TEXT_SUFFIXES = {".mdx", ".md", ".jsx", ".tsx", ".js", ".css"}
# Mintlify loads every docs.json and .css file in the tree, so an archived copy keeps neither.
SITE_FILES = {"docs.json", "style.css"}
ROOT_REF = re.compile(r"""(?<=["'(])/([^\s"')#?]+)""")
PAGE_SUFFIXES = (".mdx", ".md")
OPENAPI_FRONTMATTER = re.compile(
    r"""^(openapi:\s*["']?)(?=(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s)""",
    re.MULTILINE,
)


def version_key(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name[1:].split("."))


def site_paths(root: Path) -> frozenset[str]:
    """Every path a root-relative link can name in this tree: files, and pages without suffix."""
    files = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    pages = [f.removesuffix(s) for f in files for s in PAGE_SUFFIXES if f.endswith(s)]
    folder_pages = [f.removesuffix("/index") for f in pages if f.endswith("/index")]
    return frozenset(files + pages + folder_pages)


def prefix_root_refs(text: str, folder: str, paths: frozenset[str]) -> str:
    """Point links and assets at this version's copy. Paths it does not have keep the root
    destination, so the site redirects still apply."""
    return ROOT_REF.sub(
        lambda m: (
            f"/{folder}/{m.group(1)}" if m.group(1).rstrip("/") in paths else m.group(0)
        ),
        text,
    )


def qualify_openapi(text: str, spec: str) -> str:
    """With one spec per version, each API page must name the spec it documents."""
    return OPENAPI_FRONTMATTER.sub(lambda m: f"{m.group(1)}/{spec} ", text)


def prefix_navigation(node: Any, folder: str) -> Any:
    if isinstance(node, list):
        return [prefix_navigation(item, folder) for item in node]
    if not isinstance(node, dict):
        return node
    result: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("pages", "openapi", "root"):
            result[key] = (
                f"{folder}/{value}"
                if isinstance(value, str)
                else [
                    f"{folder}/{v}"
                    if isinstance(v, str)
                    else prefix_navigation(v, folder)
                    for v in value
                ]
            )
        else:
            result[key] = prefix_navigation(value, folder)
    return result


def version_navigation(
    docs_json: dict[str, Any], version: str, folder: str
) -> dict[str, Any]:
    navigation = {k: v for k, v in docs_json["navigation"].items() if k != "global"}
    if folder:
        navigation = prefix_navigation(navigation, folder)
    return {"version": version, "basePath": folder, **navigation}


def combined_docs_json(docs_jsons: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """docs_jsons maps each version to its docs.json, newest first."""
    latest, *older = docs_jsons
    site = docs_jsons[latest]
    versions = [{**version_navigation(site, latest, ""), "tag": "Latest"}] + [
        version_navigation(docs_jsons[v], v, v) for v in older
    ]
    navigation = {"versions": versions}
    if "global" in site["navigation"]:
        navigation["global"] = site["navigation"]["global"]
    specs = [SPEC] + [f"{v}/{SPEC}" for v in older]
    return {
        **site,
        "navigation": navigation,
        "api": {**site.get("api", {}), "openapi": specs},
    }


def rewrite_version(root: Path, folder: str) -> None:
    """Rewrite the pages of the version in root. An empty folder means the site root."""
    spec = f"{folder}/{SPEC}" if folder else SPEC
    paths = site_paths(root) if folder else frozenset()
    for path in root.rglob("*"):
        if path.suffix in TEXT_SUFFIXES and path.is_file():
            text = path.read_text(encoding="utf-8")
            new_text = qualify_openapi(prefix_root_refs(text, folder, paths), spec)
            if new_text != text:
                path.write_text(new_text, encoding="utf-8")


def combine(versions_dir: Path, out_dir: Path) -> list[str]:
    versions = sorted(
        (
            p.name
            for p in versions_dir.iterdir()
            if p.is_dir() and VERSION_DIR.match(p.name)
        ),
        key=version_key,
        reverse=True,
    )
    if not versions:
        raise SystemExit(f"no vX.Y folders in {versions_dir}")
    if out_dir.exists():
        raise SystemExit(f"{out_dir} already exists")

    docs_jsons = {
        v: json.loads((versions_dir / v / "docs.json").read_text(encoding="utf-8"))
        for v in versions
    }
    latest, *older = versions
    shutil.copytree(versions_dir / latest, out_dir)
    rewrite_version(out_dir, "")
    for version in older:
        target = out_dir / version
        shutil.copytree(versions_dir / version, target)
        for name in SITE_FILES:
            (target / name).unlink(missing_ok=True)
        rewrite_version(target, version)
    (out_dir / "docs.json").write_text(
        json.dumps(combined_docs_json(docs_jsons), indent=2) + "\n", encoding="utf-8"
    )
    return versions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("versions_dir", type=Path)
    parser.add_argument("out_dir", type=Path)
    args = parser.parse_args()
    versions = combine(args.versions_dir, args.out_dir)
    print(f"Combined {', '.join(versions)} into {args.out_dir}", file=sys.stderr)


if __name__ == "__main__":
    main()
