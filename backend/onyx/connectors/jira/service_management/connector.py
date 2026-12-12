from typing import List
from typing import Optional
from typing import Tuple
from typing import Union

from onyx.connectors.atlassian_credential import AtlassianCredential
from onyx.connectors.checkpointed import CheckpointedConnectorWithCursor
from onyx.connectors.poll import PollConnector
from onyx.connectors.types import Document
from onyx.connectors.types import DocumentMetadata
from onyx.connectors.types import DocumentSource
from onyx.utils import llm
from onyx.utils import queue


class JiraServiceManagementConnector(CheckpointedConnectorWithCursor, PollConnector):
    def __init__(self, credential: AtlassianCredential) -> None:
        super().__init__()
        self.credential = credential
        self.base_url = credential.base_url

    def _get_jira_service_desk(self) -> List[dict]:
        # Implementation to fetch service desks from JSM API
        pass

    def _get_service_desk_queue(self, service_desk_id: str) -> List[dict]:
        # Implementation to fetch queue from specific service desk
        pass

    def _get_request_comments(self, issue_key: str) -> List[dict]:
        # Implementation to fetch comments for a specific request
        pass

    def _get_document_from_request(self, request_data: dict) -> Document:
        # Convert request data to Document object
        pass

    def _get_documents_from_service_desk(self, service_desk_id: str) -> List[Document]:
        # Fetch and convert all requests from a service desk to Documents
        pass

    def _get_all_documents(self) -> List[Document]:
        service_desks = self._get_jira_service_desk()
        documents = []
        for service_desk in service_desks:
            documents.extend(self._get_documents_from_service_desk(service_desk["id"]))
        return documents

    def get_all_documents(self) -> List[Document]:
        return self._get_all_documents()

    def get_new_documents(self, cursor: Optional[str] = None) -> Tuple[List[Document], str]:
        # Implementation for incremental sync with cursor
        pass

    def get_document_source(self) -> DocumentSource:
        return DocumentSource.JIRA_SERVICE_MANAGEMENT
from typing import List
from typing import Optional
from typing import Tuple
from typing import Union

import requests
from requests.auth import HTTPBasicAuth

from onyx.connectors.atlassian_credential import AtlassianCredential
from onyx.connectors.checkpointed import CheckpointedConnectorWithCursor
from onyx.connectors.poll import PollConnector
from onyx.connectors.types import Document
from onyx.connectors.types import DocumentMetadata
from onyx.connectors.types import DocumentSource
from onyx.utils import llm
from onyx.utils import queue


class JiraServiceManagementConnector(CheckpointedConnectorWithCursor, PollConnector):
    def __init__(self, credential: AtlassianCredential) -> None:
        super().__init__()
        self.credential = credential
        self.base_url = credential.base_url
        self.auth = HTTPBasicAuth(credential.username, credential.api_token)

    def _get_jira_service_desk(self) -> List[dict]:
        url = f"{self.base_url}/rest/servicedeskapi/servicedesk"
        response = requests.get(url, auth=self.auth)
        response.raise_for_status()
        return response.json()

    def _get_service_desk_queue(self, service_desk_id: str) -> List[dict]:
        url = f"{self.base_url}/rest/servicedeskapi/servicedesk/{service_desk_id}/queue"
        response = requests.get(url, auth=self.auth)
        response.raise_for_status()
        return response.json()

    def _get_request_comments(self, issue_key: str) -> List[dict]:
        url = f"{self.base_url}/rest/servicedeskapi/request/{issue_key}/comment"
        response = requests.get(url, auth=self.auth)
        response.raise_for_status()
        return response.json()

    def _get_document_from_request(self, request_data: dict) -> Document:
        # Extract relevant fields from request_data
        title = request_data.get("summary", "")
        content = request_data.get("description", "")
        public_comments = [
            comment["body"]["value"]
            for comment in self._get_request_comments(request_data["key"])
            if comment.get("isPublic", False)
        ]
        content += "\n\n".join(public_comments)
        
        metadata = DocumentMetadata(
            source=DocumentSource.JIRA_SERVICE_MANAGEMENT,
            document_id=request_data["key"],
            url=f"{self.base_url}/browse/{request_data['key']}",
        )
        
        return Document(
            title=title,
            content=content,
            metadata=metadata,
        )

    def _get_documents_from_service_desk(self, service_desk_id: str) -> List[Document]:
        queue_data = self._get_service_desk_queue(service_desk_id)
        documents = []
        for item in queue_data:
            request_key = item.get("issueKey")
            if request_key:
                try:
                    request_data = self._get_request_data(request_key)  # Assume this method exists
                    documents.append(self._get_document_from_request(request_data))
                except Exception as e:
                    # Handle error for individual request
                    continue
        return documents

    def _get_all_documents(self) -> List[Document]:
        service_desks = self._get_jira_service_desk()
        documents = []
        for service_desk in service_desks:
            documents.extend(self._get_documents_from_service_desk(service_desk["id"]))
        return documents

    def get_all_documents(self) -> List[Document]:
        return self._get_all_documents()

    def get_new_documents(self, cursor: Optional[str] = None) -> Tuple[List[Document], str]:
        # Implementation for incremental sync with cursor
        # This is a simplified example - actual implementation would need to track
        # last modified times or use JSM's specific cursor mechanism
        documents = self._get_all_documents()
        return documents, "latest_cursor"
