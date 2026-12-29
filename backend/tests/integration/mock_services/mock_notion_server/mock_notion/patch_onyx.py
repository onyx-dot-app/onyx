"""Points Onyx's Notion connector at the mock Notion server. Test code only:
Onyx has no setting for this.

It patches one thing: the Notion API base URL in
``onyx.connectors.notion.source_operations``. The OAuth URLs need no patch,
because an integration's manual OAuth client holds them.

In a test, use ``point_onyx_at_mock`` as a context manager. For a running
Onyx, ``sitecustomize.py`` in the parent directory calls
``install_for_process`` when ``MOCK_NOTION_URL`` is set.
``route_new_processes_to_mock`` sets both for the processes that a test
process starts later, such as Celery workers.

This module imports Onyx only inside its functions, so a process can load it
before Onyx.
"""

import importlib
import importlib.abc
import importlib.machinery
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from unittest import mock

SOURCE_OPERATIONS_MODULE = "onyx.connectors.notion.source_operations"
_API_URL_ATTRIBUTE = "_NOTION_API_URL"

# The directory of sitecustomize.py.
MOCK_SERVER_DIR = Path(__file__).resolve().parent.parent


def api_url(mock_url: str) -> str:
    """The value of ``_NOTION_API_URL`` for a mock at ``mock_url``."""
    return f"{mock_url.rstrip('/')}/v1"


@contextmanager
def point_onyx_at_mock(mock_url: str) -> Iterator[None]:
    """Sends the Notion calls of this process to the mock at ``mock_url``
    until the block ends."""
    module = importlib.import_module(SOURCE_OPERATIONS_MODULE)
    with mock.patch.object(module, _API_URL_ATTRIBUTE, api_url(mock_url)):
        yield


class _PatchOnImport(importlib.abc.MetaPathFinder):
    """Sets the API URL right after the module's first import."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._done = False

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname != SOURCE_OPERATIONS_MODULE or self._done:
            return None
        spec = None
        for finder in sys.meta_path:
            if finder is self:
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None:
                break
        if spec is None or spec.loader is None:
            return spec
        loader = spec.loader
        exec_module = loader.exec_module
        url = self._url

        def exec_and_patch(module: ModuleType) -> None:
            exec_module(module)
            setattr(module, _API_URL_ATTRIBUTE, url)
            self._done = True

        loader.exec_module = exec_and_patch  # ty: ignore[invalid-assignment]
        return spec


def install_for_process(mock_url: str) -> None:
    """Sends the Notion calls of this process to the mock for its whole
    life. If the module is not imported yet, it is patched when it is."""
    url = api_url(mock_url)
    module = sys.modules.get(SOURCE_OPERATIONS_MODULE)
    if module is not None:
        setattr(module, _API_URL_ATTRIBUTE, url)
        return
    sys.meta_path.insert(0, _PatchOnImport(url))


def route_new_processes_to_mock(mock_url: str) -> None:
    """Sends the Notion calls of every Python process that this process
    starts from now on to the mock: sets ``MOCK_NOTION_URL`` and puts the
    directory of sitecustomize.py on ``PYTHONPATH``. This process does not
    change: use ``point_onyx_at_mock`` for it."""
    os.environ["MOCK_NOTION_URL"] = mock_url
    paths = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    if str(MOCK_SERVER_DIR) not in paths:
        os.environ["PYTHONPATH"] = os.pathsep.join([*paths, str(MOCK_SERVER_DIR)])
