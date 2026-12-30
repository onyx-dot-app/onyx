"""Named indexing checks for ServiceNow, composed from the gateway's
operations.

Indexing needs an instance URL and credential ServiceNow accepts, configured
knowledge bases the credential can read, and readable published articles.
"""

from collections.abc import Callable
from typing import TypeVar

from onyx.connectors.capability_checks.form_state import FormState
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CheckAdvisory,
    CheckOutput,
    CredentialCapability,
    form_config,
    sign_in_timeout_text,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    UnexpectedValidationError,
)
from onyx.connectors.servicenow.config import ServiceNowConnectorConfig
from onyx.connectors.servicenow.connector import (
    article_query,
    knowledge_bases_not_found,
    missing_knowledge_bases,
    readable_knowledge_bases,
)
from onyx.connectors.servicenow.models import ServiceNowKnowledgeBase
from onyx.connectors.servicenow.source_operations import ServiceNowSourceOperations

T = TypeVar("T")

DOCS_LINK: str = "https://docs.onyx.app/admins/connectors/official/servicenow"
PROBE_PAGE_SIZE: int = 1
# The gateway reads the base URL from the config, so no check runs without it.
REQUIRED_FIELDS: frozenset[str] = frozenset({"base_url"})
SIGN_IN_CHECK_ID: str = "servicenow_sign_in"


def gateway_from_context(
    context: CapabilityCheckContext,
) -> ServiceNowSourceOperations:
    if not isinstance(context.source_operations, ServiceNowSourceOperations):
        raise TypeError(
            "Bug: the runner constructs the registered gateway for migrated sources."
        )
    return context.source_operations


def config_from_context(context: CapabilityCheckContext) -> ServiceNowConnectorConfig:
    return form_config(context, ServiceNowConnectorConfig)


def probe(action: Callable[[], T], denied: str) -> T:
    """Validation errors from the gateway already carry a user-facing message,
    so only other failures are wrapped."""
    try:
        return action()
    except RuntimeError as error:
        raise UnexpectedValidationError(f"{denied} {error}") from error


class _SignInCheck(CapabilityCheck[ServiceNowConnectorConfig]):
    config_class = ServiceNowConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id=SIGN_IN_CHECK_ID,
            display_name="Sign in to ServiceNow",
            requires_connector_instance=False,
            requires_fields=REQUIRED_FIELDS,
            validates_binding=True,
            fails_when_unreachable=True,
            timeout_text=sign_in_timeout_text("ServiceNow"),
            docs_link=DOCS_LINK,
            remediation=(
                "Check the instance URL, the user name and password or the OAuth "
                "client, and that the user is active."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput:
        knowledge_bases: list[ServiceNowKnowledgeBase] = probe(
            lambda: readable_knowledge_bases(gateway_from_context(context), []),
            "ServiceNow did not answer.",
        )
        if not knowledge_bases:
            raise ConnectorValidationError(
                "The credential reads no active knowledge base. Give its user the "
                "knowledge role, or add it to the knowledge base's Can Read list."
            )
        return CheckOutput(
            summary=f"Signed in; {len(knowledge_bases)} knowledge bases readable"
        )


class _KnowledgeBasesCheck(CapabilityCheck[ServiceNowConnectorConfig]):
    config_class = ServiceNowConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="servicenow_knowledge_bases",
            display_name="Configured knowledge bases are readable",
            requires_connector_instance=False,
            requires_fields=REQUIRED_FIELDS,
            depends_on=(SIGN_IN_CHECK_ID,),
            docs_link=DOCS_LINK,
            remediation=(
                "Check each sys_id, that the knowledge base is active, and that the "
                "credential's user can read it."
            ),
        )

    def applies(self, form_state: FormState[ServiceNowConnectorConfig]) -> bool:
        return bool(form_state.config.knowledge_base_ids)

    def run(self, context: CapabilityCheckContext) -> None:
        kb_ids: list[str] = config_from_context(context).knowledge_base_ids or []
        missing: list[str] = probe(
            lambda: missing_knowledge_bases(gateway_from_context(context), kb_ids),
            "The configured knowledge bases could not be checked.",
        )
        if missing:
            raise knowledge_bases_not_found(missing)


class _ArticlesCheck(CapabilityCheck[ServiceNowConnectorConfig]):
    config_class = ServiceNowConnectorConfig

    def __init__(self) -> None:
        super().__init__(
            capability=CredentialCapability.INDEXING,
            check_id="servicenow_articles",
            display_name="Published articles are readable",
            requires_connector_instance=False,
            requires_fields=REQUIRED_FIELDS,
            depends_on=(SIGN_IN_CHECK_ID,),
            docs_link=DOCS_LINK,
            remediation=(
                "Give the credential's user read access to kb_knowledge, and check "
                "the user criteria of the articles."
            ),
        )

    def run(self, context: CapabilityCheckContext) -> CheckOutput | None:
        gateway: ServiceNowSourceOperations = gateway_from_context(context)
        kb_ids: list[str] = config_from_context(context).knowledge_base_ids or []

        def read_first_article() -> bool:
            readable: list[str] = [
                kb.sys_id for kb in readable_knowledge_bases(gateway, kb_ids)
            ]
            if not readable:
                return False
            # The same reads as an index run and a prune, one page each.
            gateway.list_categories(knowledge_base_ids=readable)
            query: str = article_query(readable)
            next(
                gateway.iterate_slim_articles(query=query, page_size=PROBE_PAGE_SIZE),
                None,
            )
            page = next(
                gateway.iterate_articles(query=query, page_size=PROBE_PAGE_SIZE),
                None,
            )
            return bool(page)

        if probe(read_first_article, "The credential cannot read articles."):
            return None
        return CheckOutput(
            advisories=[
                CheckAdvisory(
                    message="No published article in scope to read. Nothing will be indexed."
                )
            ]
        )


def build_servicenow_indexing_checks() -> list[CapabilityCheck]:
    return [_SignInCheck(), _KnowledgeBasesCheck(), _ArticlesCheck()]
