# Sandbox image files

The `craft-runtime` image (`deployment/craft-runtime/Dockerfile`) copies these
files. This directory has no Dockerfile of its own.

| File | Use |
| --- | --- |
| `install-browser.sh` | Installs the pinned Chrome for Testing and writes `/opt/chrome/browser.cdx.json` |
| `firewall-init.sh` | Installed as `/usr/local/bin/firewall-init` in the `container` target: the proxy CA and the iptables egress lockdown |
| `templates/pptx/` | Presentation templates, copied to `/workspace/templates/pptx/` |

See "Image files" in `../README.md` for the browser pin and its audits.
