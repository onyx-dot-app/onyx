"""The Entra groups that a cc-pair's stored access names.

A file or folder with permissions of its own can grant an Entra group that no
site role assignment names. Group sync expands only the site's groups, so it
reads these from the stored access to expand them too."""

import re

from ee.onyx.db.external_perm import fetch_referenced_external_group_ids_for_cc_pair
from onyx.access.utils import build_ext_group_name_for_onyx
from onyx.configs.constants import DocumentSource
from onyx.connectors.microsoft_utils.sharepoint_principals import GUID_RE
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ConnectorCredentialPair

# An Entra group is stored as `<display name>_<group id>`.
_ENTRA_GROUP_NAME_RE = re.compile(rf"_({GUID_RE})$", re.IGNORECASE)
# A SharePoint site group is stored as `<site url>::<title>`.
_SITE_GROUP_SEPARATOR = "::"


def stored_entra_group_names(
    cc_pair: ConnectorCredentialPair, source: DocumentSource
) -> dict[str, str]:
    """The stored Entra group names, without the source prefix, that the
    pair's documents and nodes grant access to, mapped to their group ids."""
    source_prefix = build_ext_group_name_for_onyx("", source)
    with get_session_with_current_tenant() as db_session:
        stored_ids = fetch_referenced_external_group_ids_for_cc_pair(
            db_session, cc_pair, source_prefix
        )
    names: dict[str, str] = {}
    for stored_id in stored_ids:
        name = stored_id.removeprefix(source_prefix)
        if _SITE_GROUP_SEPARATOR in name:
            continue
        if match := _ENTRA_GROUP_NAME_RE.search(name):
            names[name] = match.group(1)
    return names
