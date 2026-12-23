import time
from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import uuid4

import httpx2

from ee.onyx.server.documents.manage_access import CCPairManageAccessRow
from onyx.connectors.models import InputType
from onyx.db.enums import AccessType, ConnectorCredentialPairStatus, ConnectorManageRole
from onyx.server.documents.models import (
    CCPairFullInfo,
    ConnectorCredentialPairIdentifier,
    ConnectorIndexingStatusLite,
    ConnectorStatus,
    DocumentSource,
    DocumentSyncStatus,
)
from tests.integration.common_utils.constants import API_SERVER_URL, MAX_DELAY
from tests.integration.common_utils.document_index import DocumentIndexClient
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.connector import ConnectorManager
from tests.integration.common_utils.managers.credential import CredentialManager
from tests.integration.common_utils.test_models import DATestCCPair, DATestUser


def _cc_pair_creator(
    connector_id: int,
    credential_id: int,
    user_performing_action: DATestUser,
    name: str | None = None,
    access_type: AccessType = AccessType.PUBLIC,
    groups: list[int] | None = None,
    data_access: list[int] | None = None,
) -> DATestCCPair:
    name = f"{name}-cc-pair" if name else f"test-cc-pair-{uuid4()}"

    response = client.put(
        f"{API_SERVER_URL}/manage/connector/{connector_id}/credential/{credential_id}",
        json={
            "name": name,
            "access_type": access_type.value,
            "manage_access": [
                {"group_id": group_id, "role": ConnectorManageRole.EDITOR.value}
                for group_id in groups or []
            ],
            "data_access": data_access,
        },
        headers=user_performing_action.headers,
    )
    response.raise_for_status()
    payload = response.json()

    return DATestCCPair(
        id=int(payload["data"]),
        name=name,
        connector_id=connector_id,
        credential_id=credential_id,
        access_type=access_type,
        groups=groups or [],
    )


class CCPairManager:
    @staticmethod
    def create_from_scratch(
        user_performing_action: DATestUser,
        name: str | None = None,
        access_type: AccessType = AccessType.PUBLIC,
        groups: list[int] | None = None,
        source: DocumentSource = DocumentSource.FILE,
        input_type: InputType = InputType.LOAD_STATE,
        connector_specific_config: dict[str, Any] | None = None,
        credential_json: dict[str, Any] | None = None,
        refresh_freq: int | None = None,
        data_access: list[int] | None = None,
    ) -> DATestCCPair:
        connector = ConnectorManager.create(
            user_performing_action=user_performing_action,
            name=name,
            source=source,
            input_type=input_type,
            connector_specific_config=connector_specific_config,
            access_type=access_type,
            groups=groups,
            refresh_freq=refresh_freq,
        )
        credential = CredentialManager.create(
            user_performing_action=user_performing_action,
            credential_json=credential_json,
            name=name,
            source=source,
            curator_public=(access_type == AccessType.PUBLIC),
            groups=groups,
        )
        cc_pair = _cc_pair_creator(
            connector_id=connector.id,
            credential_id=credential.id,
            name=name,
            access_type=access_type,
            groups=groups,
            data_access=data_access,
            user_performing_action=user_performing_action,
        )
        return cc_pair

    @staticmethod
    def create(
        connector_id: int,
        credential_id: int,
        user_performing_action: DATestUser,
        name: str | None = None,
        access_type: AccessType = AccessType.PUBLIC,
        groups: list[int] | None = None,
    ) -> DATestCCPair:
        cc_pair = _cc_pair_creator(
            connector_id=connector_id,
            credential_id=credential_id,
            name=name,
            access_type=access_type,
            groups=groups,
            user_performing_action=user_performing_action,
        )
        return cc_pair

    @staticmethod
    def get_manage_access(
        cc_pair_id: int, user_performing_action: DATestUser
    ) -> list[CCPairManageAccessRow]:
        response = client.get(
            f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair_id}/manage-access",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [CCPairManageAccessRow(**row) for row in response.json()]

    @staticmethod
    def set_manage_access(
        cc_pair_id: int,
        manage_access: dict[int, ConnectorManageRole],
        user_performing_action: DATestUser,
    ) -> list[CCPairManageAccessRow]:
        response = client.put(
            f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair_id}/manage-access",
            json={
                "manage_access": [
                    {"group_id": group_id, "role": role.value}
                    for group_id, role in manage_access.items()
                ]
            },
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [CCPairManageAccessRow(**row) for row in response.json()]

    @staticmethod
    def pause_cc_pair(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> None:
        result = client.put(
            url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/status",
            json={"status": "PAUSED"},
            headers=user_performing_action.headers,
        )
        result.raise_for_status()

    @staticmethod
    def unpause_cc_pair(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> None:
        result = client.put(
            url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/status",
            json={"status": "ACTIVE"},
            headers=user_performing_action.headers,
        )
        result.raise_for_status()

    @staticmethod
    def delete(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> None:
        cc_pair_identifier = ConnectorCredentialPairIdentifier(
            connector_id=cc_pair.connector_id,
            credential_id=cc_pair.credential_id,
        )
        result = client.post(
            url=f"{API_SERVER_URL}/manage/admin/deletion-attempt",
            json=cc_pair_identifier.model_dump(),
            headers=user_performing_action.headers,
        )
        result.raise_for_status()

    @staticmethod
    def get_single(
        cc_pair_id: int,
        user_performing_action: DATestUser,
    ) -> CCPairFullInfo | None:
        response = client.get(
            f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair_id}",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        cc_pair_json = response.json()
        return CCPairFullInfo(**cc_pair_json)

    @staticmethod
    def get_data_access_group_ids(
        cc_pair_id: int,
        user_performing_action: DATestUser,
    ) -> set[int]:
        """The pair's data-access groups that the caller can see."""
        response = client.get(
            f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair_id}/data-access",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return {group["id"] for group in response.json()["groups"]}

    @staticmethod
    def set_data_access(
        cc_pair_id: int,
        group_ids: list[int],
        user_performing_action: DATestUser,
    ) -> httpx2.Response:
        return client.put(
            f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair_id}/data-access",
            json={"group_ids": group_ids},
            headers=user_performing_action.headers,
        )

    @staticmethod
    def get_indexing_status_by_id(
        cc_pair_id: int,
        user_performing_action: DATestUser,
    ) -> ConnectorIndexingStatusLite | None:
        response = client.post(
            f"{API_SERVER_URL}/manage/admin/connector/indexing-status",
            headers=user_performing_action.headers,
            json={"get_all_connectors": True},
        )
        response.raise_for_status()
        indexing_status_response = response.json()
        for connectors_by_source in indexing_status_response:
            connectors = connectors_by_source["indexing_statuses"]
            for connector in connectors:
                if connector["cc_pair_id"] == cc_pair_id:
                    return ConnectorIndexingStatusLite(**connector)

        return None

    @staticmethod
    def get_indexing_statuses(
        user_performing_action: DATestUser,
    ) -> list[ConnectorIndexingStatusLite]:
        response = client.post(
            f"{API_SERVER_URL}/manage/admin/connector/indexing-status",
            headers=user_performing_action.headers,
            json={"get_all_connectors": True},
        )
        response.raise_for_status()
        indexing_status_response = response.json()
        indexing_statuses = []
        for connectors_by_source in indexing_status_response:
            connectors = connectors_by_source["indexing_statuses"]
            indexing_statuses.extend(
                ConnectorIndexingStatusLite(**connector) for connector in connectors
            )
        return indexing_statuses

    @staticmethod
    def get_connector_statuses(
        user_performing_action: DATestUser,
    ) -> list[ConnectorStatus]:
        response = client.get(
            f"{API_SERVER_URL}/manage/admin/connector/status",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        return [ConnectorStatus(**status) for status in response.json()]

    @staticmethod
    def verify(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
        verify_deleted: bool = False,
    ) -> None:
        all_cc_pairs = CCPairManager.get_connector_statuses(user_performing_action)
        for retrieved_cc_pair in all_cc_pairs:
            if retrieved_cc_pair.cc_pair_id == cc_pair.id:
                if verify_deleted:
                    # We assume that this check will be performed after the deletion is
                    # already waited for
                    raise ValueError(
                        f"CC pair {cc_pair.id} found but should be deleted"
                    )
                if (
                    retrieved_cc_pair.name == cc_pair.name
                    and retrieved_cc_pair.connector.id == cc_pair.connector_id
                    and retrieved_cc_pair.credential.id == cc_pair.credential_id
                    and retrieved_cc_pair.access_type == cc_pair.access_type
                    and set(retrieved_cc_pair.groups) == set(cc_pair.groups)
                ):
                    return

        if not verify_deleted:
            raise ValueError(f"CC pair {cc_pair.id} not found")

    @staticmethod
    def run_once(
        cc_pair: DATestCCPair,
        from_beginning: bool,
        user_performing_action: DATestUser,
    ) -> int:
        """Returns the number of cc_pairs marked with an indexing trigger.
        Run-once skips a cc_pair with an unfinished attempt and still
        returns success, so 0 means nothing will run."""
        body = {
            "connector_id": cc_pair.connector_id,
            "credential_ids": [cc_pair.credential_id],
            "from_beginning": from_beginning,
        }
        result = client.post(
            url=f"{API_SERVER_URL}/manage/admin/connector/run-once",
            json=body,
            headers=user_performing_action.headers,
        )
        result.raise_for_status()
        num_triggers: int = result.json()["data"]
        return num_triggers

    @staticmethod
    def wait_for_indexing_inactive(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
        timeout: float = MAX_DELAY,
    ) -> None:
        """wait for the number of docs to be indexed on the connector.
        This is used to test pausing a connector in the middle of indexing and
        terminating that indexing."""
        print(f"Indexing wait for inactive starting: cc_pair={cc_pair.id}")
        start = time.monotonic()
        while True:
            fetched_cc_pairs = CCPairManager.get_indexing_statuses(
                user_performing_action
            )
            for fetched_cc_pair in fetched_cc_pairs:
                if fetched_cc_pair.cc_pair_id != cc_pair.id:
                    continue

                if fetched_cc_pair.in_progress:
                    continue

                print(f"Indexing is inactive: cc_pair={cc_pair.id}")
                return

            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise TimeoutError(
                    f"Indexing wait for inactive timed out: cc_pair={cc_pair.id} timeout={timeout}s"
                )

            print(
                f"Indexing wait for inactive still waiting: cc_pair={cc_pair.id} elapsed={elapsed:.2f} timeout={timeout}s"
            )
            time.sleep(1)

    @staticmethod
    def wait_for_indexing_in_progress(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
        timeout: float = MAX_DELAY,
        num_docs: int = 16,
    ) -> None:
        """wait for the number of docs to be indexed on the connector.
        This is used to test pausing a connector in the middle of indexing and
        terminating that indexing."""
        start = time.monotonic()
        while True:
            fetched_cc_pairs = CCPairManager.get_indexing_statuses(
                user_performing_action
            )
            for fetched_cc_pair in fetched_cc_pairs:
                if fetched_cc_pair.cc_pair_id != cc_pair.id:
                    continue

                if not fetched_cc_pair.in_progress:
                    continue

                if fetched_cc_pair.docs_indexed < num_docs:
                    print(
                        f"Indexing in progress: cc_pair={cc_pair.id} "
                        f"docs_indexed={fetched_cc_pair.docs_indexed} num_docs={num_docs}"
                    )
                    continue

                if fetched_cc_pair.docs_indexed >= num_docs:
                    print(
                        "Indexed at least the requested number of docs: "
                        f"cc_pair={cc_pair.id} "
                        f"docs_indexed={fetched_cc_pair.docs_indexed} "
                        f"num_docs={num_docs}"
                    )
                    return

            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise TimeoutError(
                    f"Indexing in progress wait timed out: cc_pair={cc_pair.id} timeout={timeout}s"
                )

            print(
                f"Indexing in progress waiting: cc_pair={cc_pair.id} elapsed={elapsed:.2f} timeout={timeout}s"
            )
            time.sleep(1)

    @staticmethod
    def wait_for_indexing_completion(
        cc_pair: DATestCCPair,
        after: datetime,
        user_performing_action: DATestUser,
        timeout: float = MAX_DELAY,
        fail_on_repeated_error: bool = False,
    ) -> None:
        """after: Wait for an indexing success time after this time

        fail_on_repeated_error: raise as soon as the pair enters the repeated
        error state. A connector without a refresh frequency enters it after one
        failed attempt, and the scheduler does not retry it, so waiting longer
        cannot succeed."""
        start = time.monotonic()
        while True:
            fetched_cc_pairs = CCPairManager.get_indexing_statuses(
                user_performing_action
            )
            for fetched_cc_pair in fetched_cc_pairs:
                if fetched_cc_pair.cc_pair_id != cc_pair.id:
                    continue

                if fetched_cc_pair.in_progress:
                    continue

                if (
                    fetched_cc_pair.last_success
                    and fetched_cc_pair.last_success > after
                ):
                    print(f"Indexing complete: cc_pair={cc_pair.id}")
                    DocumentIndexClient().refresh()
                    return

                if fail_on_repeated_error and fetched_cc_pair.in_repeated_error_state:
                    raise RuntimeError(
                        f"Indexing failed and will not be retried: cc_pair={cc_pair.id} "
                        f"last_status={fetched_cc_pair.last_status}"
                    )

            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise TimeoutError(
                    f"Indexing wait timed out: cc_pair={cc_pair.id} timeout={timeout}s"
                )

            print(
                f"Indexing wait for completion: cc_pair={cc_pair.id} elapsed={elapsed:.2f} timeout={timeout}s"
            )
            time.sleep(1)

    @staticmethod
    def prune(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> None:
        result = client.post(
            url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/prune",
            headers=user_performing_action.headers,
        )
        result.raise_for_status()

    @staticmethod
    def last_pruned(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> datetime | None:
        response = client.get(
            url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/last_pruned",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        response_str = response.json()

        if not isinstance(response_str, str):
            return None

        try:
            return datetime.fromisoformat(response_str)
        except ValueError:
            return None

    @staticmethod
    def wait_for_prune(
        cc_pair: DATestCCPair,
        after: datetime,
        user_performing_action: DATestUser,
        timeout: float = MAX_DELAY,
    ) -> None:
        """after: The task register time must be after this time."""
        start = time.monotonic()
        while True:
            last_pruned = CCPairManager.last_pruned(cc_pair, user_performing_action)
            if last_pruned and last_pruned > after:
                print(f"Pruning complete: cc_pair={cc_pair.id}")
                DocumentIndexClient().refresh()
                return

            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise TimeoutError(
                    f"CC pair pruning was not completed within {timeout} seconds"
                )

            print(
                f"Waiting for CC pruning to complete. elapsed={elapsed:.2f} timeout={timeout}"
            )
            time.sleep(1)

    @staticmethod
    def _start_sync(
        path: str,
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
        timeout: float,
    ) -> None:
        """Start a sync. A pair runs one sync of a kind at a time, so a 409 means
        that an earlier one still runs. That one can have read the source before
        the change under test, and it stamps its start time, so waiting for a sync
        newer than the change would wait for the next beat. Ask again until the
        earlier one ends."""
        start = time.monotonic()
        while True:
            response = client.post(
                url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/{path}",
                headers=user_performing_action.headers,
            )
            if response.status_code != 409:
                response.raise_for_status()
                return
            if time.monotonic() - start > timeout:
                raise TimeoutError(
                    f"{path} could not start within {timeout} seconds: {response.text}"
                )
            time.sleep(1)

    @staticmethod
    def sync(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
        timeout: float = MAX_DELAY,
    ) -> None:
        """Start a permission sync and a group sync that both begin after this
        call. `timeout` limits the wait for an earlier sync to end."""
        CCPairManager._start_sync(
            "sync-permissions", cc_pair, user_performing_action, timeout
        )
        CCPairManager.sync_groups(cc_pair, user_performing_action, timeout)

    @staticmethod
    def sync_groups(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
        timeout: float = MAX_DELAY,
    ) -> None:
        CCPairManager._start_sync(
            "sync-groups", cc_pair, user_performing_action, timeout
        )

    @staticmethod
    def get_doc_sync_task(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> datetime | None:
        doc_sync_response = client.get(
            url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/sync-permissions",
            headers=user_performing_action.headers,
        )
        doc_sync_response.raise_for_status()
        doc_sync_response_str = doc_sync_response.json()

        if not isinstance(doc_sync_response_str, str):
            return None

        try:
            return datetime.fromisoformat(doc_sync_response_str)
        except ValueError:
            return None

    @staticmethod
    def get_group_sync_task(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> datetime | None:
        group_sync_response = client.get(
            url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/sync-groups",
            headers=user_performing_action.headers,
        )
        group_sync_response.raise_for_status()
        group_sync_response_str = group_sync_response.json()

        if not isinstance(group_sync_response_str, str):
            return None

        try:
            return datetime.fromisoformat(group_sync_response_str)
        except ValueError:
            return None

    @staticmethod
    def get_doc_sync_statuses(
        cc_pair: DATestCCPair,
        user_performing_action: DATestUser,
    ) -> list[DocumentSyncStatus]:
        response = client.get(
            url=f"{API_SERVER_URL}/manage/admin/cc-pair/{cc_pair.id}/get-docs-sync-status",
            headers=user_performing_action.headers,
        )
        response.raise_for_status()
        doc_sync_statuses: list[DocumentSyncStatus] = []
        for doc_sync_status in response.json():
            last_synced = doc_sync_status.get("last_synced")
            if last_synced:
                last_synced = datetime.fromisoformat(last_synced)

            last_modified = doc_sync_status.get("last_modified")
            if last_modified:
                last_modified = datetime.fromisoformat(last_modified)

            doc_sync_statuses.append(
                DocumentSyncStatus(
                    doc_id=doc_sync_status["doc_id"],
                    last_synced=last_synced,
                    last_modified=last_modified,
                )
            )

        return doc_sync_statuses

    @staticmethod
    def wait_for_sync(
        cc_pair: DATestCCPair,
        after: datetime,
        user_performing_action: DATestUser,
        timeout: float = MAX_DELAY,
        number_of_updated_docs: int = 0,
        should_wait_for_group_sync: bool = True,
        should_wait_for_index_sync: bool = True,
        # Docs whose permission change must reach the index before this returns
        doc_ids: Collection[str] | None = None,
        group_sync_after: datetime | None = None,
    ) -> None:
        """after: The task register time must be after this time.

        The index wait passes when `number_of_updated_docs` docs are synced and
        every doc in `doc_ids` is synced. Pass `doc_ids` when a test checks the
        access of specific docs, since any other doc can fill the count.
        """
        doc_synced = False
        group_synced = False
        group_start = group_sync_after or after
        start = time.monotonic()
        while True:
            doc_last_synced = CCPairManager.get_doc_sync_task(
                cc_pair, user_performing_action
            )
            group_last_synced = CCPairManager.get_group_sync_task(
                cc_pair, user_performing_action
            )

            if not doc_synced and doc_last_synced and doc_last_synced > after:
                print(f"doc_last_synced: {doc_last_synced}")
                print(f"sync command start time: {after}")
                print(f"permission sync complete: cc_pair={cc_pair.id}")
                doc_synced = True

            if (
                not group_synced
                and group_last_synced
                and group_last_synced > group_start
            ):
                print(f"group_last_synced: {group_last_synced}")
                print(f"sync command start time: {group_start}")
                print(f"group sync complete: cc_pair={cc_pair.id}")
                group_synced = True

            if doc_synced and (group_synced or not should_wait_for_group_sync):
                break

            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise TimeoutError(
                    f"Permission sync was not completed within {timeout} seconds"
                )

            print(
                f"Waiting for CC sync to complete. elapsed={elapsed:.2f} timeout={timeout}"
            )
            time.sleep(1)

        time.sleep(1)

        if not should_wait_for_index_sync:
            return

        print("waiting for document index sync")
        start = time.monotonic()
        while True:
            doc_sync_statuses = CCPairManager.get_doc_sync_statuses(
                cc_pair=cc_pair,
                user_performing_action=user_performing_action,
            )
            synced_doc_ids = {
                doc_sync_status.doc_id
                for doc_sync_status in doc_sync_statuses
                if (
                    doc_sync_status.last_synced is not None
                    and doc_sync_status.last_modified is not None
                    and doc_sync_status.last_synced >= doc_sync_status.last_modified
                    and doc_sync_status.last_synced >= after
                    and doc_sync_status.last_modified >= after
                )
            }
            missing_doc_ids = set(doc_ids or ()) - synced_doc_ids

            if len(synced_doc_ids) >= number_of_updated_docs and not missing_doc_ids:
                print(f"all docs synced: cc_pair={cc_pair.id}")
                DocumentIndexClient().refresh()
                return

            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise TimeoutError(
                    f"Document index sync was not completed within {timeout} seconds. "
                    f"synced={len(synced_doc_ids)} expected={number_of_updated_docs} "
                    f"missing_doc_ids={sorted(missing_doc_ids)}"
                )

            print(
                f"Waiting for document index sync to complete. elapsed={elapsed:.2f} timeout={timeout}"
            )
            time.sleep(1)

    @staticmethod
    def wait_for_deletion_completion(
        user_performing_action: DATestUser,
        cc_pair_id: int | None = None,
    ) -> None:
        """if cc_pair_id is not specified, just waits until no connectors are in the deleting state.
        if cc_pair_id is specified, checks to ensure the specific cc_pair_id is gone.
        We had a bug where the connector was paused in the middle of deleting, so specifying the
        cc_pair_id is good to do."""
        start = time.monotonic()
        while True:
            cc_pairs = CCPairManager.get_indexing_statuses(user_performing_action)
            if cc_pair_id:
                done = all(cc_pair.cc_pair_id != cc_pair_id for cc_pair in cc_pairs)
            else:
                done = all(
                    cc_pair.cc_pair_status != ConnectorCredentialPairStatus.DELETING
                    for cc_pair in cc_pairs
                )
            if done:
                DocumentIndexClient().refresh()
                return

            if time.monotonic() - start > MAX_DELAY:
                raise TimeoutError(
                    f"CC pairs deletion was not completed within the {MAX_DELAY} seconds"
                )
            else:
                print("Some CC pairs are still being deleted, waiting...")
            time.sleep(2)
