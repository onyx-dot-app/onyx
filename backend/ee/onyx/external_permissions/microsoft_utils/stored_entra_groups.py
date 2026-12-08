"""The Entra groups that a cc-pair's stored access names.

A file or folder with permissions of its own can grant an Entra group that no
site role assignment names. Group sync expands only the site's groups, so it
reads these from the stored access to expand them too."""

import re

from ee.onyx.db.external_perm import fetch_referenced_external_group_ids_for_cc_pair
from onyx.access.utils import build_ext_group_name_for_onyx
from onyx.configs.constants import DocumentSource
from onyx.connectors.microsoft_utils.sharepoint_principals import (
    ENTRA_GROUP_OWNERS_SUFFIX,
    GUID_RE,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ConnectorCredentialPair


def stored_entra_group_ids(
    cc_pair: ConnectorCredentialPair, source: DocumentSource
) -> set[str]:
    """The Entra group ids that the pair's documents and nodes grant access to:
    bare ids, and `<group id>_o` for a Microsoft 365 group's owners."""
    source_prefix = build_ext_group_name_for_onyx("", source)
    with get_session_with_current_tenant() as db_session:
        stored_ids = fetch_referenced_external_group_ids_for_cc_pair(
            db_session, cc_pair, source_prefix
        )
    return {
        group_id
        for stored_id in stored_ids
        if re.fullmatch(
            f"{GUID_RE}(?:{ENTRA_GROUP_OWNERS_SUFFIX})?",
            group_id := stored_id.removeprefix(source_prefix),
            re.IGNORECASE,
        )
    }
