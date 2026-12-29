"""Points Onyx's Google connectors at the mock Drive server. Test code only:
Onyx has no setting for this.

It patches four things:

- the Google client builder, so every API client (and its batch requests)
  uses the mock's URL as the discovery document's root URL;
- the token endpoint of service account keys (Onyx sets Google's);
- the token endpoint of OAuth credentials (the Google library sets Google's);
- the Docs and Forms API URLs, which the Drive connector calls without a
  client.

In a test, use ``point_onyx_at_mock`` as a context manager. For a running
Onyx, ``sitecustomize.py`` in the parent directory calls
``install_for_process`` when ``MOCK_GDRIVE_URL`` is set.
For the processes that a test process starts later, such as the Celery
workers of the integration tests, which other test modules use too:
``route_new_processes_through_switch`` before they start, and
``mock_switch_on`` around the tests that want the mock. Their calls go to
Google outside that block.

This module imports Onyx only inside its functions, so a process can load it
before Onyx.
"""

import importlib
import importlib.abc
import importlib.machinery
import json
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

type _ModulePatch = Callable[[ModuleType], dict[str, object]]

# The directory of sitecustomize.py.
MOCK_SERVER_DIR = Path(__file__).resolve().parent.parent


def _base(url: str) -> str:
    return url if url.endswith("/") else f"{url}/"


class _Switch:
    """A file that holds the mock's URL while the mock is on. Read at each
    patched call, so a process that started earlier follows it."""

    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def base(self) -> str | None:
        try:
            url = self.path.read_text().strip()
        except FileNotFoundError:
            return None
        return _base(url) if url else None


class _SwitchedURL(str):
    """A Google URL that names the mock while the switch is on. Its value
    stays Google's; ``str()`` (what requests sends) and ``format()`` read
    the switch."""

    _google_url: str
    _switch: _Switch
    _mock_path: str

    def __new__(
        cls, google_url: str, switch: _Switch, mock_path: str
    ) -> "_SwitchedURL":
        value = super().__new__(cls, google_url)
        value._google_url = google_url
        value._switch = switch
        value._mock_path = mock_path
        return value

    def _current(self) -> str:
        base = self._switch.base()
        return self._google_url if base is None else base + self._mock_path

    def __str__(self) -> str:
        return self._current()

    def format(self, *args: Any, **kwargs: Any) -> str:
        return self._current().format(*args, **kwargs)


class _RedirectedBuilder:
    """Google's ``build_from_document`` with the mock as the root URL."""

    def __init__(self, current: Callable[..., Any], base: str | _Switch) -> None:
        # Wrap Google's builder, not an earlier redirect, so the newest patch
        # selects the URL.
        self.original: Callable[..., Any] = (
            current.original if isinstance(current, _RedirectedBuilder) else current
        )
        self.base = base

    def __call__(self, service: Any, *args: Any, **kwargs: Any) -> Any:
        base = self.base if isinstance(self.base, str) else self.base.base()
        if base is None:
            return self.original(service, *args, **kwargs)
        if isinstance(service, bytes):
            service = service.decode("utf-8")
        doc = json.loads(service) if isinstance(service, str) else dict(service)
        # Batch requests read the root URL from the document, so an
        # api_endpoint client option would not move them.
        doc["rootUrl"] = base
        doc["mtlsRootUrl"] = base
        return self.original(doc, *args, **kwargs)


def _module_patches(base: str | _Switch) -> dict[str, _ModulePatch]:
    def url(google_url: str, mock_path: str) -> str:
        if isinstance(base, str):
            return base + mock_path
        return _SwitchedURL(google_url, base, mock_path)

    token_uri = url("https://oauth2.googleapis.com/token", "token")

    def client_builder(module: ModuleType) -> dict[str, object]:
        return {
            "build_from_document": _RedirectedBuilder(module.build_from_document, base)
        }

    def oauth_token_endpoint(_module: ModuleType) -> dict[str, object]:
        return {"_GOOGLE_OAUTH2_TOKEN_ENDPOINT": token_uri}

    def service_account_token_endpoint(_module: ModuleType) -> dict[str, object]:
        return {"GOOGLE_TOKEN_URI": token_uri}

    def docs_and_forms(module: ModuleType) -> dict[str, object]:
        return {
            "_DOCS_API_DOCUMENT_URL": url(
                module._DOCS_API_DOCUMENT_URL, "v1/documents/{doc_id}"
            ),
            "_FORMS_API_FORM_URL": url(
                module._FORMS_API_FORM_URL, "v1/forms/{form_id}"
            ),
        }

    return {
        "googleapiclient.discovery": client_builder,
        "google.oauth2.credentials": oauth_token_endpoint,
        "onyx.connectors.google_utils.google_auth": service_account_token_endpoint,
        "onyx.connectors.google_drive.source_operations": docs_and_forms,
    }


@contextmanager
def point_onyx_at_mock(mock_url: str) -> Iterator[None]:
    """Sends the Google calls of this process to the mock at ``mock_url``
    until the block ends. Imports the patched Onyx modules."""
    with ExitStack() as stack:
        for module_name, patch in _module_patches(_base(mock_url)).items():
            module = importlib.import_module(module_name)
            for name, value in patch(module).items():
                stack.enter_context(mock.patch.object(module, name, value))
        yield


class _PatchOnImport(importlib.abc.MetaPathFinder):
    """Patches a module right after its first import."""

    def __init__(self, patches: dict[str, _ModulePatch]) -> None:
        self._patches = patches

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        # Keep the patch until the module runs: a find_spec probe does not
        # always import the module.
        patch = self._patches.get(fullname)
        if patch is None:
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

        def exec_and_patch(module: ModuleType) -> None:
            exec_module(module)
            for name, value in patch(module).items():
                setattr(module, name, value)
            self._patches.pop(fullname, None)

        loader.exec_module = exec_and_patch  # ty: ignore[invalid-assignment]
        return spec


def install_for_process(mock_url: str) -> None:
    """Sends the Google calls of this process to the mock for its whole life.
    A module that is not imported yet is patched when it is."""
    _install(_module_patches(_base(mock_url)))


def install_switch_for_process(switch_path: str) -> None:
    """Sends the Google calls of this process to the mock while the file at
    ``switch_path`` holds its URL, and to Google otherwise."""
    _install(_module_patches(_Switch(switch_path)))


def _install(patches: dict[str, _ModulePatch]) -> None:
    pending: dict[str, _ModulePatch] = {}
    for module_name, patch in patches.items():
        module = sys.modules.get(module_name)
        if module is None:
            pending[module_name] = patch
            continue
        for name, value in patch(module).items():
            setattr(module, name, value)
    if pending:
        sys.meta_path.insert(0, _PatchOnImport(pending))


def process_env_for_mock(mock_url: str) -> dict[str, str]:
    """The environment that sends the Google calls of a new Python process
    to the mock: ``MOCK_GDRIVE_URL``, and ``PYTHONPATH`` with the directory
    of sitecustomize.py to put in front of the process's own path."""
    return {"MOCK_GDRIVE_URL": mock_url, "PYTHONPATH": str(MOCK_SERVER_DIR)}


def route_new_processes_through_switch(switch_path: str) -> None:
    """Every Python process that this process starts from now on sends its
    Google calls to the mock while ``mock_switch_on`` holds the switch, and
    to Google otherwise: sets ``MOCK_GDRIVE_SWITCH`` and puts the directory
    of sitecustomize.py on ``PYTHONPATH``. This process does not change: use
    ``point_onyx_at_mock`` for it."""
    os.environ["MOCK_GDRIVE_SWITCH"] = switch_path
    paths = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    if str(MOCK_SERVER_DIR) not in paths:
        os.environ["PYTHONPATH"] = os.pathsep.join([*paths, str(MOCK_SERVER_DIR)])


@contextmanager
def mock_switch_on(switch_path: str, mock_url: str) -> Iterator[None]:
    """The processes of ``route_new_processes_through_switch`` send their
    Google calls to ``mock_url`` until the block ends."""
    path = Path(switch_path)
    path.write_text(mock_url)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
