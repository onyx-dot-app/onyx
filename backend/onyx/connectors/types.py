from enum import Enum


class DocumentSource(str, Enum):
    JIRA = "jira"
    JIRA_SERVICE_MANAGEMENT = "jira_service_management"