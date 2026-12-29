"""Points a running Onyx at the mock Notion server, with no change to Onyx.

Python imports ``sitecustomize`` at startup when its directory is on the
path. To use it, start the API server and every Celery worker with:

    PYTHONPATH=<this directory> MOCK_NOTION_URL=http://localhost:9660

Without ``MOCK_NOTION_URL`` this file does nothing. See README.md.
"""

import os

_MOCK_URL = os.environ.get("MOCK_NOTION_URL", "").strip()

if _MOCK_URL:
    from mock_notion.patch_onyx import (  # ty: ignore[unresolved-import]
        install_for_process,
    )

    install_for_process(_MOCK_URL)
