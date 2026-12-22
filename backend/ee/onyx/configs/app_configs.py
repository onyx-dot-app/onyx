import json
import os

from onyx.configs.app_configs import _float_env_or_default, _int_env

#####
# Auto Permission Sync
#####
# should generally only be used for sources that support polling of permissions
# e.g. can pull in only permission changes rather than having to go through all
# documents every time
DEFAULT_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("DEFAULT_PERMISSION_DOC_SYNC_FREQUENCY") or 5 * 60
)


#####
# Confluence
#####

# In seconds, default is 30 minutes
CONFLUENCE_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("CONFLUENCE_PERMISSION_GROUP_SYNC_FREQUENCY") or 30 * 60
)
# In seconds, default is 30 minutes
CONFLUENCE_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("CONFLUENCE_PERMISSION_DOC_SYNC_FREQUENCY") or 30 * 60
)
# This is a boolean that determines if anonymous access is public
# Default behavior is to not make the page public and instead add a group
# that contains all the users that we found in Confluence
CONFLUENCE_ANONYMOUS_ACCESS_IS_PUBLIC = (
    os.environ.get("CONFLUENCE_ANONYMOUS_ACCESS_IS_PUBLIC", "").lower() == "true"
)


#####
# JIRA
#####

# In seconds, default is 30 minutes
JIRA_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("JIRA_PERMISSION_DOC_SYNC_FREQUENCY") or 30 * 60
)
# In seconds, default is 30 minutes
JIRA_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("JIRA_PERMISSION_GROUP_SYNC_FREQUENCY") or 30 * 60
)


#####
# Canvas
#####
# In seconds, default is 30 minutes
CANVAS_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("CANVAS_PERMISSION_DOC_SYNC_FREQUENCY") or 30 * 60
)
# In seconds, default is 30 minutes
CANVAS_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("CANVAS_PERMISSION_GROUP_SYNC_FREQUENCY") or 30 * 60
)


#####
# Box
#####
# Aligned with SharePoint (the closest analog: enterprise file storage with
# folder hierarchy + collaborations): doc sync every 30 minutes, group sync
# every 5 minutes.
BOX_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("BOX_PERMISSION_DOC_SYNC_FREQUENCY") or 30 * 60
)
BOX_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("BOX_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)


#####
# Google Drive
#####
GOOGLE_DRIVE_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("GOOGLE_DRIVE_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)


#####
# Gmail
#####

# In seconds. A removed reader keeps the group's mail until the next sync.
GMAIL_PERMISSION_GROUP_SYNC_FREQUENCY = 5 * 60


#####
# GitHub
#####
# In seconds, default is 5 minutes
GITHUB_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("GITHUB_PERMISSION_DOC_SYNC_FREQUENCY") or 5 * 60
)
# In seconds, default is 5 minutes
GITHUB_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("GITHUB_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)


#####
# Slack
#####
SLACK_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("SLACK_PERMISSION_DOC_SYNC_FREQUENCY") or 5 * 60
)


#####
# Teams
#####
# In seconds, default is 5 minutes
TEAMS_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("TEAMS_PERMISSION_DOC_SYNC_FREQUENCY") or 5 * 60
)

# In seconds, default is 5 minutes
TEAMS_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("TEAMS_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)

#####
# Outlook
#####
# Polls keep readers current as mail changes, so the sync only repairs what
# a poll missed and catches deletions.
OUTLOOK_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("OUTLOOK_PERMISSION_DOC_SYNC_FREQUENCY") or 24 * 60 * 60
)

#####
# SharePoint
#####
# In seconds, default is 30 minutes
SHAREPOINT_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("SHAREPOINT_PERMISSION_DOC_SYNC_FREQUENCY") or 30 * 60
)

# In seconds, default is 5 minutes
SHAREPOINT_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("SHAREPOINT_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)

# In seconds, default is 30 minutes
ONEDRIVE_PERMISSION_DOC_SYNC_FREQUENCY_S = int(
    os.environ.get("ONEDRIVE_PERMISSION_DOC_SYNC_FREQUENCY") or 30 * 60
)

# In seconds, default is 5 minutes
ONEDRIVE_PERMISSION_GROUP_SYNC_FREQUENCY_S = int(
    os.environ.get("ONEDRIVE_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)

#####
# Linear
#####

# In seconds, default is 5 minutes
LINEAR_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("LINEAR_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)
# In seconds, default is 1 hour: how long an issue moved between teams keeps
# its old readers. A sync is one call per 250 issues against the 1,500 calls
# per hour the indexing polls share.
LINEAR_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("LINEAR_PERMISSION_DOC_SYNC_FREQUENCY") or 60 * 60
)

#####
# DealCloud
#####

# In seconds. A doc sync lists every entry id in scope, and a group sync reads
# every user group.
DEALCLOUD_PERMISSION_SYNC_FREQUENCY = 30 * 60

#####
# YouTrack
#####

# In seconds, default 30 minutes. Each run walks every issue in scope.
YOUTRACK_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("YOUTRACK_PERMISSION_GROUP_SYNC_FREQUENCY") or 30 * 60
)
# In seconds, default 30 minutes. Bounds how long an issue whose visibility
# or project changed keeps its old readers.
YOUTRACK_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("YOUTRACK_PERMISSION_DOC_SYNC_FREQUENCY") or 30 * 60
)

#####
# Egnyte
#####

# In seconds, default 6 hours. Each run costs one API call per folder, and
# Egnyte allows a token about 1,000 calls a day by default.
EGNYTE_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("EGNYTE_PERMISSION_DOC_SYNC_FREQUENCY") or 6 * 60 * 60
)
# In seconds, default 6 hours. Each run costs one API call per custom group.
EGNYTE_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("EGNYTE_PERMISSION_GROUP_SYNC_FREQUENCY") or 6 * 60 * 60
)

#####
# Zendesk
#####
# In seconds, default 6 hours. A run reads the ticket export (1,000 tickets per
# request) or every article, plus each ticket's comments with grant_end_users.
ZENDESK_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("ZENDESK_PERMISSION_DOC_SYNC_FREQUENCY") or 6 * 60 * 60
)
# In seconds, default 6 hours. A run reads every user (100 per request) and
# every group and organization membership.
ZENDESK_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("ZENDESK_PERMISSION_GROUP_SYNC_FREQUENCY") or 6 * 60 * 60
)

#####
# Azure Data Lake Storage
#####

# In seconds, default 1 hour. Each run reads the ACL of every file and
# directory in scope.
AZURE_DATALAKE_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("AZURE_DATALAKE_PERMISSION_DOC_SYNC_FREQUENCY") or 60 * 60
)
# In seconds, default 30 minutes. Each run reads every Entra group's members.
AZURE_DATALAKE_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("AZURE_DATALAKE_PERMISSION_GROUP_SYNC_FREQUENCY") or 30 * 60
)

#####
# Windows file share (SMB)
#####

# In seconds, default 1 hour. Each run reads the access list of every file
# and folder in scope.
SMB_PERMISSION_DOC_SYNC_FREQUENCY = max(
    1, _int_env("SMB_PERMISSION_DOC_SYNC_FREQUENCY", 60 * 60) or 60 * 60
)
# In seconds, default 30 minutes. Each run reads the members of every
# security group of the domain.
SMB_PERMISSION_GROUP_SYNC_FREQUENCY = max(
    1, _int_env("SMB_PERMISSION_GROUP_SYNC_FREQUENCY", 30 * 60) or 30 * 60
)

#####
# Zoom
#####
# In seconds, default is 5 minutes
ZOOM_PERMISSION_GROUP_SYNC_FREQUENCY = int(
    os.environ.get("ZOOM_PERMISSION_GROUP_SYNC_FREQUENCY") or 5 * 60
)
# In seconds, default is 6 hours: a sync lists every host's whole recording
# history, about 170 calls per host, and reads the share settings of every
# recording, one call each.
ZOOM_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("ZOOM_PERMISSION_DOC_SYNC_FREQUENCY") or 6 * 60 * 60
)

#####
# HubSpot
#####

# In seconds, default is 1 hour: a sync pages every record (100 per call) and
# asks for the viewers of 20 records per call, about 1,500 calls per 24,000 records.
HUBSPOT_PERMISSION_DOC_SYNC_FREQUENCY = int(
    os.environ.get("HUBSPOT_PERMISSION_DOC_SYNC_FREQUENCY") or 60 * 60
)


####
# Celery Job Frequency
####
CHECK_TTL_MANAGEMENT_TASK_FREQUENCY_IN_HOURS = float(
    os.environ.get("CHECK_TTL_MANAGEMENT_TASK_FREQUENCY_IN_HOURS") or 1
)  # float for easier testing


STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY")

# JWT Public Key URL
JWT_PUBLIC_KEY_URL: str | None = os.getenv("JWT_PUBLIC_KEY_URL", None)


# Super Users
SUPER_USERS = json.loads(os.environ.get("SUPER_USERS", "[]"))
SUPER_CLOUD_API_KEY: str | None = os.environ.get("SUPER_CLOUD_API_KEY")

# Gates the cloud-superuser impersonation endpoint. Disabled by default; must be
# explicitly opted into via env var.
IMPERSONATION_ENABLED = os.environ.get("IMPERSONATION_ENABLED", "").lower() == "true"

POSTHOG_API_KEY = os.environ.get("POSTHOG_API_KEY")
POSTHOG_HOST = os.environ.get("POSTHOG_HOST") or "https://us.i.posthog.com"
POSTHOG_DEBUG_LOGS_ENABLED = (
    os.environ.get("POSTHOG_DEBUG_LOGS_ENABLED", "").lower() == "true"
)

MARKETING_POSTHOG_API_KEY = os.environ.get("MARKETING_POSTHOG_API_KEY")

HUBSPOT_TRACKING_URL = os.environ.get("HUBSPOT_TRACKING_URL")

GATED_TENANTS_KEY = "gated_tenants"
# Playground tenants in the read-only week after their trial.
READ_ONLY_TENANTS_KEY = "read_only_tenants"

# Cloud deletes a gated tenant only when its last chat message or Craft session
# is older than this many days, or it has never had one.
TENANT_DECOMMISSION_IDLE_DAYS = 60

# Cloud data plane URL - self-hosted instances call this to reach cloud proxy endpoints
# Used when MULTI_TENANT=false (self-hosted mode)
CLOUD_DATA_PLANE_URL = os.environ.get(
    "CLOUD_DATA_PLANE_URL", "https://cloud.onyx.app/api"
)

# Log export collects pod stdout, pod state, and events through the Kubernetes API
# when the api_server runs in Kubernetes. Off by default: it needs a service
# account with read access to pods, which the Helm chart grants only to the
# api-server when logExport.kubernetes.enabled is set.
LOG_EXPORT_KUBERNETES_ENABLED = (
    os.environ.get("LOG_EXPORT_KUBERNETES_ENABLED") or "false"
).lower() == "true"
# Most recent lines read from each container log stream.
LOG_EXPORT_KUBERNETES_TAIL_LINES = int(
    os.environ.get("LOG_EXPORT_KUBERNETES_TAIL_LINES") or 100_000
)
# Byte cap per container log stream, and for all streams in one export.
LOG_EXPORT_KUBERNETES_MAX_BYTES_PER_STREAM = int(
    os.environ.get("LOG_EXPORT_KUBERNETES_MAX_BYTES_PER_STREAM") or 25 * 1024 * 1024
)
LOG_EXPORT_KUBERNETES_MAX_TOTAL_BYTES = int(
    os.environ.get("LOG_EXPORT_KUBERNETES_MAX_TOTAL_BYTES") or 500 * 1024 * 1024
)

#####
# Personal index
#####
# Seconds a search waits for the source to confirm access to documents whose
# only grant is the user's own user pair. The chunks of a check that does not
# answer in time are left out with a notice.
PERSONAL_INDEX_RECHECK_BUDGET_S = _float_env_or_default(
    "PERSONAL_INDEX_RECHECK_BUDGET_S", 1.5
)
