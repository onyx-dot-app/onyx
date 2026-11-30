"""Configuration for the Jira Service Management (JSM) connector.

JSM is a specialized Jira product for IT service management, customer support,
and operations. Tickets in a JSM project are ordinary Jira issues that live in a
project whose ``projectTypeKey`` is ``service_desk``. The existing Jira
connector already knows how to index those issues (description, comments,
status, assignee, hierarchy, checkpointed incremental sync, and EE permission
sync); the only thing that differs for JSM is the *source* the documents are
attributed to and the project-type guard used during validation.

We therefore reuse :class:`JiraConnectorConfig` verbatim rather than duplicate
its field policy. ``JiraServiceManagementConnectorConfig`` is a thin alias so the
registry can attach a dedicated config class to the new ``DocumentSource``.
"""

from onyx.connectors.jira.config import JiraConnectorConfig


class JiraServiceManagementConnectorConfig(JiraConnectorConfig):
    """Connector config for Jira Service Management projects.

    Identical shape to :class:`JiraConnectorConfig` (``jira_base_url``,
    ``project_key``/``jql_query`` scope, ``comment_email_blacklist``,
    ``labels_to_skip``, ``batch_size``, ``scoped_token``). A dedicated class is
    kept so the registry and frontend can bind JSM independently of Jira.
    """