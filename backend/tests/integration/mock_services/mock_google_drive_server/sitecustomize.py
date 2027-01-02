"""Points a running Onyx at the mock Drive server, with no change to Onyx.

Python imports ``sitecustomize`` at startup when its directory is on the
path. To use it, start the API server and every Celery worker with:

    PYTHONPATH=<this directory> MOCK_GDRIVE_URL=http://localhost:9650/

Without ``MOCK_GDRIVE_URL`` this file does nothing. See README.md.

``MOCK_GDRIVE_SWITCH`` names a file instead: the process sends its Google
calls to the URL in that file while it exists (``mock_switch_on``).
"""

import os

_MOCK_URL = os.environ.get("MOCK_GDRIVE_URL", "").strip()
_MOCK_SWITCH = os.environ.get("MOCK_GDRIVE_SWITCH", "").strip()

if _MOCK_URL:
    from mock_gdrive.patch_onyx import (  # ty: ignore[unresolved-import]
        install_for_process,
    )

    install_for_process(_MOCK_URL)
elif _MOCK_SWITCH:
    from mock_gdrive.patch_onyx import (  # ty: ignore[unresolved-import]
        install_switch_for_process,
    )

    install_switch_for_process(_MOCK_SWITCH)
