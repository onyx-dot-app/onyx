"""Accept only a Playwright update: its pin, its lock entries, and its requirements.

The task bumps the pin in pyproject.toml and lets uv relock Playwright, so the
lock and the exported requirements may change Playwright and the packages it
depends on, before or after the update. Every other package stays the same.
"""

import re
import subprocess
import sys
import tomllib
from typing import Any

PIN = re.compile(r'"playwright==([0-9]+(?:\.[0-9]+)*)"')
REQUIREMENT = re.compile(
    r"^([A-Za-z0-9][^\s=;]*)==[^\n]*\\\n((?:    --hash=[^\n]*\n)+)", re.MULTILINE
)
REQUIREMENTS = (
    "backend/requirements/default.txt",
    "backend/requirements/dev.txt",
    "backend/requirements/ee.txt",
    "backend/requirements/model_server.txt",
)
ALLOWED = {"pyproject.toml", "uv.lock", *REQUIREMENTS}


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True)


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def without_pin(value: Any) -> Any:
    """The lock data with every Playwright version specifier blanked."""
    if isinstance(value, dict):
        blank = value.get("name") == "playwright" and "specifier" in value
        return {
            k: "PIN" if blank and k == "specifier" else without_pin(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [without_pin(v) for v in value]
    return value


def packages(lock: dict[str, Any]) -> dict[str, list[Any]]:
    by_name: dict[str, list[Any]] = {}
    for package in lock.get("package", []):
        by_name.setdefault(package["name"], []).append(without_pin(package))
    return by_name


def playwright_closure(lock: dict[str, list[Any]]) -> set[str]:
    """Playwright and every package it depends on, directly or not."""
    closure: set[str] = set()
    pending = ["playwright"]
    while pending:
        name = pending.pop()
        if name in closure:
            continue
        closure.add(name)
        pending.extend(
            d["name"] for p in lock.get(name, []) for d in p.get("dependencies", [])
        )
    return closure


def outside(closure: set[str], text: str) -> str:
    """The requirements file without the closure's entries and the `# via` comments."""
    text = REQUIREMENT.sub(lambda m: "" if normalize(m[1]) in closure else m[0], text)
    return re.sub(r"^\s+#.*\n", "", text, flags=re.MULTILINE)


def verify(base: str, head: str) -> None:
    ancestor = git("merge-base", base, head).strip()
    changed = set(git("diff", "--name-only", ancestor, head).splitlines())
    if not changed <= ALLOWED or not {"pyproject.toml", "uv.lock"} <= changed:
        raise ValueError(
            "A Playwright update must change only pyproject.toml, uv.lock and backend/requirements"
        )

    def read(ref: str, path: str) -> str:
        return git("show", f"{ref}:{path}")

    old_project, new_project = (
        read(ancestor, "pyproject.toml"),
        read(head, "pyproject.toml"),
    )
    old_pins, new_pins = PIN.findall(old_project), PIN.findall(new_project)
    if (
        len(old_pins) != 1
        or len(new_pins) != 1
        or PIN.sub("PIN", old_project) != PIN.sub("PIN", new_project)
    ):
        raise ValueError(
            "A Playwright update must change only the Playwright pin in pyproject.toml"
        )
    old_version, new_version = old_pins[0], new_pins[0]
    if version_key(new_version) <= version_key(old_version):
        raise ValueError("A Playwright update must increase the version")

    old_lock, new_lock = (
        tomllib.loads(read(ancestor, "uv.lock")),
        tomllib.loads(read(head, "uv.lock")),
    )
    # uv can reorder the same environment markers when it resolves a new pin.
    for lock in (old_lock, new_lock):
        if "resolution-markers" in lock:
            lock["resolution-markers"].sort()
    old_packages, new_packages = packages(old_lock), packages(new_lock)
    closure = playwright_closure(old_packages) | playwright_closure(new_packages)
    if {k: v for k, v in old_lock.items() if k != "package"} != {
        k: v for k, v in new_lock.items() if k != "package"
    } or any(
        old_packages.get(name) != new_packages.get(name)
        for name in (old_packages.keys() | new_packages.keys()) - closure
    ):
        raise ValueError(
            "uv.lock may change only Playwright and the packages it depends on"
        )
    locked = new_packages.get("playwright", [])
    if [p["version"] for p in locked] != [new_version] or any(
        not url.startswith("https://files.pythonhosted.org/packages/")
        for url in re.findall(r"'url': '([^']+)'", repr(locked))
    ):
        raise ValueError("uv.lock must lock the pinned Playwright from PyPI")
    lock_hashes = set(re.findall(r"sha256:[0-9a-f]{64}", repr(locked)))

    present = set(git("ls-tree", "--name-only", head, "--", *REQUIREMENTS).splitlines())
    existed = set(
        git("ls-tree", "--name-only", ancestor, "--", *REQUIREMENTS).splitlines()
    )
    if existed - present:
        raise ValueError("A Playwright update must keep every requirements file")
    for path in sorted(present):
        before, after = read(ancestor, path), read(head, path)
        if outside(closure, before) != outside(closure, after):
            raise ValueError(
                f"{path} may change only Playwright and the packages it depends on"
            )
        entries = [m[0] for m in REQUIREMENT.finditer(after) if m[1] == "playwright"]
        if entries or re.search(r"^playwright==", before, re.MULTILINE):
            if (
                len(entries) != 1
                or not entries[0].startswith(f"playwright=={new_version} ")
                or set(re.findall(r"sha256:[0-9a-f]{64}", entries[0])) != lock_hashes
            ):
                raise ValueError(
                    f"{path} must list the Playwright version and hashes uv.lock records"
                )


if __name__ == "__main__":
    verify(sys.argv[1], sys.argv[2])
