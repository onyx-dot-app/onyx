"""Check the local sandbox image builds with Docker and Go stand-ins."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCKER = r"""
case "$1 $2" in
  "buildx bake")
    [ "$REGISTRY_IMAGE:$TAG" = onyx-sandbox:audit ]
    echo "${!#}" >> "$TEST_DIR/targets"
    ;;
  "image inspect")
    [ "${!#}" = onyx-sandbox:audit ]
    echo PATH=/usr/bin
    ;;
  "context show") echo local ;;
  "build --builder")
    [ "$3 $4 $5 $6 $7" = "local --platform linux/amd64 --tag onyx-sandbox-rootfs:audit" ]
    cd "${!#}"
    grep -qx "FROM onyx-sandbox:audit" Dockerfile
    grep -qx "COPY guest-daemon /craft-fc/bin/guest-daemon" Dockerfile
    grep -qx "COPY egress-relay /craft-fc/bin/egress-relay" Dockerfile
    grep -qx PATH=/usr/bin guest.env
    grep -qx guest-daemon guest-daemon
    grep -qx egress-relay egress-relay
    touch "$TEST_DIR/converted"
    exit "$CONVERSION_STATUS"
    ;;
  *) exit 99 ;;
esac
"""
GO = r"""
[ "$CGO_ENABLED/$GOOS/$GOARCH" = 0/linux/amd64 ]
[ "$1 $2 $3 $4 $5" = "-C microvm build -trimpath -o" ]
for package in "$7" "$8"; do
  name="${package#./cmd/}"
  echo "$name" > "$6/$name"
done
"""


class SandboxImageTests(unittest.TestCase):
    def resolve(self, component: str, failure: bool = False) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, script in {
                "docker": DOCKER,
                "go": GO,
                "file": "echo 'ELF x86-64 statically linked'",
            }.items():
                executable = root / name
                executable.write_text("#!/bin/bash\nset -eu\n" + script)
                executable.chmod(0o755)
            result = subprocess.run(
                ["bash", ".github/scripts/base-image-ref.sh", component],
                cwd=REPO,
                env={
                    **os.environ,
                    "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                    "TEST_DIR": directory,
                    "CONVERSION_STATUS": "42" if failure else "0",
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 42 if failure else 0, result.stderr)
            target = "container" if component == "sandbox-container" else "runtime"
            self.assertEqual((root / "targets").read_text(), target + "\n")
            self.assertEqual(
                (root / "converted").exists(), component == "sandbox-rootfs"
            )
            tags = {
                "sandbox": "onyx-sandbox:audit",
                "sandbox-container": "onyx-sandbox:audit-container",
                "sandbox-rootfs": "onyx-sandbox-rootfs:audit",
            }
            self.assertEqual(result.stdout, "" if failure else tags[component] + "\n")

    def test_build_only_requested_image(self) -> None:
        for component in ("sandbox", "sandbox-container", "sandbox-rootfs"):
            with self.subTest(component=component):
                self.resolve(component)

    def test_failed_conversion_returns_no_reference(self) -> None:
        self.resolve("sandbox-rootfs", failure=True)
