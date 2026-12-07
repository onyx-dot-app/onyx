from collections.abc import Mapping

LABEL_SANDBOX_ID = "onyx.app/sandbox-id"
LABEL_TENANT_ID = "onyx.app/tenant-id"
LABEL_PROVISIONING_ATTEMPT = "onyx.app/provisioning-attempt"
LABEL_K8S_COMPONENT = "app.kubernetes.io/component"
LABEL_K8S_COMPONENT_SANDBOX = "sandbox"
LABEL_K8S_MANAGED_BY = "app.kubernetes.io/managed-by"
LABEL_K8S_MANAGED_BY_ONYX = "onyx"

LABEL_DOCKER_COMPONENT = "onyx.app/component"
LABEL_DOCKER_COMPONENT_SANDBOX = "craft-sandbox"
LABEL_DOCKER_NETWORK = "onyx.app/sandbox-network"

LABEL_SANDBOX_KIND = "onyx.app/sandbox-kind"
SANDBOX_KIND_HARNESS = "harness"


def is_harness_resource(labels: Mapping[str, str] | None) -> bool:
    return (labels or {}).get(LABEL_SANDBOX_KIND) == SANDBOX_KIND_HARNESS
