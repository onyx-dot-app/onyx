"""Who may read each file and list each folder of a Windows file share.

Access comes from the NTFS access list alone, which is right only when the
share permissions let in every domain user. Onyx reads the share permissions
when the service account may, and otherwise relies on the admin's
``share_permissions_confirmed``. When neither shows that the share lets in
every domain user, every file and folder gets no access: a sync never keeps
access that the share may refuse. Nothing is ever public: Everyone and
Authenticated Users become the synced group of the domain's users, and Domain
Users is a group like any other. A term with exclusions becomes an exclusion group.
"""

from ee.onyx.external_permissions.microsoft_utils.principal_sets import (
    ExpansionLimitError,
    ResolvedPrincipals,
    resolve,
)
from ee.onyx.external_permissions.smb.acl import (
    DaclReaders,
    UnresolvableDenyError,
    dacl_readers,
)
from ee.onyx.external_permissions.smb.directory import ActiveDirectory
from ee.onyx.external_permissions.smb.exclusion_groups import exclusion_group_id
from ee.onyx.external_permissions.smb.share_access import share_lets_in_every_user
from onyx.access.models import ExternalAccess
from onyx.configs.app_configs import SMB_ACL_READ_CONCURRENCY
from onyx.connectors.smb.access import SmbAccessWalker
from onyx.connectors.smb.models import EmailAttribute
from onyx.connectors.smb.security_descriptor import SecurityDescriptor
from onyx.connectors.smb.source_operations import (
    SmbAccessDeniedError,
    SmbNotFoundError,
    SmbSourceOperations,
)
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import run_functions_tuples_in_parallel

logger = setup_logger()


class SmbAccessResolver(SmbAccessWalker):
    def __init__(
        self,
        ops: SmbSourceOperations,
        email_attribute: EmailAttribute,
        share_permissions_confirmed: bool,
        prefix_crosses_link: bool = False,
    ) -> None:
        self._ops = ops
        self._directory = ActiveDirectory(ops, email_attribute)
        self._share_permissions_confirmed = share_permissions_confirmed
        # The files then come from another share than the one checked.
        self._share_open: bool | None = False if prefix_crosses_link else None
        if prefix_crosses_link:
            logger.warning(
                "The path prefix passes through a link, so the share "
                "permissions cannot be checked and every file gets no access"
            )

    def _share_lets_in_every_user(self) -> bool:
        """Read once per walk. A read error raises, so the sync fails rather
        than changing access."""
        if self._share_open is None:
            self._share_open = share_lets_in_every_user(
                self._ops, self._directory, self._share_permissions_confirmed
            )
            if not self._share_open:
                logger.warning(
                    "The share is not shown to let in every domain user, so "
                    "every file and folder gets no access"
                )
        return self._share_open

    def _read_descriptor(self, path: str) -> SecurityDescriptor | None:
        """None for a path that was deleted during the walk, or whose access
        list the service account may not read. Each other failure raises, so
        a server error fails the sync rather than making files private."""
        try:
            return self._ops.read_security_descriptor(path=path)
        except SmbNotFoundError:
            logger.info("%s was deleted during the walk", path or "\\")
            return None
        except SmbAccessDeniedError:
            logger.warning(
                "%s stays private: the service account may not read its access list",
                path or "\\",
            )
            return None

    def _external_access(
        self, path: str, descriptor: SecurityDescriptor | None
    ) -> ExternalAccess:
        if descriptor is None:
            return ExternalAccess.empty()
        try:
            readers: DaclReaders = dacl_readers(descriptor, self._directory)
            resolved: ResolvedPrincipals = resolve(
                readers.principals, self._directory, ExternalAccess.MAX_NUM_ENTRIES
            )
            group_ids: set[str] = resolved.group_ids | {
                exclusion_group_id(term, self._directory.domain_sid())
                for term in resolved.exclusion_terms
            }
        except (ExpansionLimitError, UnresolvableDenyError) as e:
            logger.error("%s stays private: %s", path or "\\", e)
            return ExternalAccess.empty()
        if resolved.everyone:
            group_ids.add(self._directory.everyone_group_id())
        access = ExternalAccess(
            external_user_emails=resolved.user_emails,
            external_user_group_ids=group_ids,
            is_public=False,
        )
        # The permission writer skips an oversized entry and keeps the old
        # access, which can be wider than the new one.
        if access.num_entries > ExternalAccess.MAX_NUM_ENTRIES:
            logger.error(
                "%s stays private: %s entries is over %s",
                path or "\\",
                access.num_entries,
                ExternalAccess.MAX_NUM_ENTRIES,
            )
            return ExternalAccess.empty()
        return access

    def paths_access(self, paths: list[str]) -> dict[str, ExternalAccess]:
        if not self._share_lets_in_every_user():
            return {path: ExternalAccess.empty() for path in paths}
        # The reads run in parallel. The directory lookups do not: its caches
        # are plain dicts.
        descriptors: list[SecurityDescriptor | None] = run_functions_tuples_in_parallel(
            [(self._read_descriptor, (path,)) for path in paths],
            max_workers=SMB_ACL_READ_CONCURRENCY,
        )
        return {
            path: self._external_access(path, descriptor)
            for path, descriptor in zip(paths, descriptors, strict=True)
        }


def build_access_walker(
    ops: SmbSourceOperations,
    email_attribute: EmailAttribute,
    share_permissions_confirmed: bool,
    prefix_crosses_link: bool,
) -> SmbAccessWalker:
    return SmbAccessResolver(
        ops, email_attribute, share_permissions_confirmed, prefix_crosses_link
    )
