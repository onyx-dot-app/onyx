#!/bin/bash
set -euo pipefail

work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT
export CRAFT_SMOKE_DIR="$work_dir"

for tool in sh awk grep cp stat mktemp python pip node npm npx uv uvx gh git curl rg jq zip unzip zstd \
    agent-browser Xvfb xvfb-run certutil soffice pdftoppm pdfinfo fc-match; do
    command -v "$tool" >/dev/null
done
# The Helm preflight script checks for reflink support on the node.
cp --reflink=auto /etc/hosts "$work_dir/hosts"
stat -f "$work_dir" >/dev/null
for removed in onyx-cli opencode bun iptables gosu corepack; do
    if command -v "$removed" >/dev/null; then
        echo "Unexpected legacy tool: $removed" >&2
        exit 1
    fi
done
test ! -e /usr/local/lib/node_modules/corepack
test ! -e /workspace/user_library
test ! -e /workspace/attachments
test ! -e /opt/onyx/runtime.json
command -v "${AGENT_BROWSER_EXECUTABLE_PATH:?Browser path must be set}" >/dev/null
"$AGENT_BROWSER_EXECUTABLE_PATH" --version
python -m pip check
test "$(bash -lc 'command -v python')" = /opt/onyx/python/bin/python
agent-browser --version
node /opt/onyx/browser-service/main.ts --check | grep -qx 'browser-service ok'
test -f /opt/onyx/browser-service/LICENSE-T3
uv --version
gh --version
fc-match Carlito
python - <<'PY'
import json
import os
from pathlib import Path
from urllib.parse import quote

import cryptography
import defusedxml
import lxml.etree
import matplotlib
import numpy as np
import pandas as pd
import pdfplumber
import power_pptx
import requests
from docx import Document
from PIL import Image
from pptx import Presentation

# Compare the npm query result with the manifests that made it into the image.
installed = set()
for root in (Path("/usr/local/lib/node_modules"), Path("/opt/onyx/browser-service/node_modules")):
    for manifest in root.rglob("package.json"):
        parent = manifest.parent.parent
        if parent.name.startswith("@"):
            parent = parent.parent
        if parent.name == "node_modules":
            package = json.loads(manifest.read_text())
            installed.add(f"pkg:npm/{quote(package['name'])}@{quote(package['version'])}")
inventory = json.loads(Path("/opt/onyx/npm.cdx.json").read_text())
purls = [item["purl"] for item in inventory["components"]]
assert len(purls) == len(installed) and set(purls) == installed, installed ^ set(purls)

matplotlib.use("Agg")
import matplotlib.pyplot as plt

work = Path(os.environ["CRAFT_SMOKE_DIR"])
document = Document()
document.add_paragraph("Craft runtime document conversion")
document.save(str(work / "document.docx"))
pd.DataFrame({"value": np.array([1, 2, 3])}).to_excel(work / "sheet.xlsx", index=False)
assert pd.read_excel(work / "sheet.xlsx")["value"].tolist() == [1, 2, 3]
for template in Path("/workspace/templates/pptx").glob("*.pptx"):
    assert len(Presentation(str(template)).slides) > 0
presentation = Presentation()
presentation.slides.add_slide(presentation.slide_layouts[0])
presentation.save(str(work / "python-slides.pptx"))
plt.plot([1, 2, 3])
plt.savefig(work / "chart.png")
with Image.open(work / "chart.png") as image:
    assert image.width > 0
PY
node <<'JS'
const fs = require('fs');
const path = require('path');
const PptxGenJS = require('pptxgenjs');
const sharp = require('sharp');
(async () => {
    const work = process.env.CRAFT_SMOKE_DIR;
    const svg = '/opt/onyx/assets/icons/lucide/icons/circle-check.svg';
    const tablerSvg = '/opt/onyx/assets/icons/tabler/icons/outline/shield-check.svg';
    fs.accessSync(tablerSvg);
    fs.accessSync('/opt/onyx/assets/icons/lucide/LICENSE');
    fs.accessSync('/opt/onyx/assets/icons/tabler/LICENSE');
    const png = path.join(work, 'icon.png');
    await sharp(svg).resize(128).png().toFile(png);
    await sharp(tablerSvg).resize(128).png().toFile(path.join(work, 'tabler.png'));
    const deck = new PptxGenJS();
    deck.addSlide().addImage({path: png, x: 1, y: 1, w: 1, h: 1});
    await deck.writeFile({fileName: path.join(work, 'node-slides.pptx')});
})().catch(error => { console.error(error); process.exit(1); });
JS

timeout --kill-after=10s 90 soffice "-env:UserInstallation=file://$work_dir/lo-profile" \
    --headless --convert-to pdf --outdir "$work_dir" \
    "$work_dir/document.docx" "$work_dir/sheet.xlsx" "$work_dir/node-slides.pptx"
for name in document sheet node-slides; do
    test -s "$work_dir/$name.pdf"
    pdfinfo "$work_dir/$name.pdf" >/dev/null
done
pdftoppm -f 1 -singlefile -scale-to 200 -png "$work_dir/document.pdf" "$work_dir/preview"
test -s "$work_dir/preview.png"

guest_html=/tmp/craft-runtime-browser-$$.html
trap 'rm -rf "$work_dir"; rm -f "$guest_html"' EXIT
printf '<html><body>craft-browser-ready</body></html>' > "$guest_html"
chmod 0644 "$guest_html"
# shellcheck disable=SC2016
timeout --kill-after=10s 60 runuser -u sandbox -- xvfb-run -a bash -c '
    set -euo pipefail
    export AGENT_BROWSER_HEADED=true AGENT_BROWSER_ALLOW_FILE_ACCESS=true
    trap "agent-browser --session craft-runtime-smoke close" EXIT
    agent-browser --session craft-runtime-smoke open "file://$1"
    agent-browser --session craft-runtime-smoke get text body | rg -q craft-browser-ready
' bash "$guest_html"
printf 'Craft runtime smoke checks passed.\n'
