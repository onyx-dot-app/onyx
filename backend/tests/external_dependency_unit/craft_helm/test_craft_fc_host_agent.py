"""Render tests for the Craft Firecracker host agent (craft.sandboxRuntime).

Everything is off by default. With firecracker on, the agent must land on the
Firecracker sandbox nodes with the host access it needs, and its pods may reach
sandbox-proxy. A wrong render here fails only at runtime on a KVM node."""

import json
import re
from typing import Any

import pytest
import yaml

from tests.external_dependency_unit.craft_helm.rendering import (
    CHART_DIR,
    render_chart,
    skip_or_fail,
)

_TEMPLATE = "templates/craft-fc-host-agent.yaml"
_CONFIGMAP_TEMPLATE = "templates/configmap.yaml"
_PROXY_POLICY_TEMPLATE = "templates/sandbox-proxy/networkpolicy.yaml"
_PODTEMPLATE_TEMPLATE = "templates/sandbox-podtemplate.yaml"
_PREPULLER_TEMPLATE = "templates/sandbox-image-prepuller.yaml"
_PREFLIGHT_TEMPLATE = "templates/craft-fc-preflight.yaml"
# Terraform puts this taint on Firecracker nodes; kubelet does not count VM memory.
_KVM_TOLERATION = {
    "key": "onyx.app/kvm",
    "operator": "Equal",
    "value": "true",
    "effect": "NoSchedule",
}
# The pods that call the agents get the mTLS client certificate.
_CLIENT_TEMPLATES = [
    "templates/api-deployment.yaml",
    "templates/celery-worker-heavy.yaml",
    "templates/celery-worker-scheduled-tasks.yaml",
]
_CLIENT_DIR = "/etc/onyx/craft-fc-agent-client"
_AGENT_NS = "onyx-sandbox-runtime"
_REG_VALUE = "reg-test-0123456789abcdef0123456789"
_FIRECRACKER = [
    "--set",
    "craft.sandboxRuntime=firecracker",
    "--set-string",
    "global.version=v5.2.0",
    "--set-string",
    "craft.hostAgent.image.tag=0.1.0",
    "--set-string",
    "craft.hostAgent.tls.existingSecret=host-agent-tls",
    "--set-string",
    "craft.hostAgent.client.existingSecret=agent-client",
    "--set",
    "auth.sandboxNodeRegistration.enabled=true",
    "--set-string",
    f"auth.sandboxNodeRegistration.values.sandbox_node_registration_secret={_REG_VALUE}",
]


def _render(extra_args: list[str], template: str = _TEMPLATE) -> list[dict[str, Any]]:
    """Rendered documents, or [] when the template renders nothing."""
    result = render_chart([*extra_args, "--show-only", template])
    if result.returncode != 0:
        # --show-only on an empty template is a helm error, not empty output.
        if "could not find template" in result.stderr:
            return []
        if "missing in charts/" in result.stderr:
            skip_or_fail(f"chart dependencies not built: {result.stderr.strip()}")
        pytest.fail(f"helm template failed: {result.stderr.strip()}")
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _by_kind(docs: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    return next(d for d in docs if d["kind"] == kind)


def _configmap_data(extra_args: list[str]) -> dict[str, str]:
    return _render(extra_args, _CONFIGMAP_TEMPLATE)[0]["data"]


def _proxy_ingress_sources(extra_args: list[str]) -> list[dict[str, Any]]:
    policy = _render(extra_args, _PROXY_POLICY_TEMPLATE)[0]
    return policy["spec"]["ingress"][0]["from"]


def _ns_selector(namespace: str) -> dict[str, Any]:
    return {"matchLabels": {"kubernetes.io/metadata.name": namespace}}


@pytest.mark.parametrize("runtime", [[], ["--set", "craft.sandboxRuntime=pod"]])
def test_no_firecracker_without_its_inputs(runtime: list[str]) -> None:
    """Default "auto" with global.version=latest and no node registration
    renders no agent, like "pod"."""
    assert _render(runtime) == []
    assert _configmap_data(runtime)["SANDBOX_RUNTIME"] == ("pod" if runtime else "auto")
    assert _proxy_ingress_sources(runtime) == [
        {"namespaceSelector": _ns_selector("onyx-sandboxes")}
    ]


def test_firecracker_wires_sandbox_runtime_once() -> None:
    data = _configmap_data(
        [*_FIRECRACKER, "--set-string", "configMap.SANDBOX_RUNTIME=pod"]
    )
    assert data["SANDBOX_RUNTIME"] == "firecracker"


def test_agent_namespace_is_privileged() -> None:
    namespace = _by_kind(_render(_FIRECRACKER), "Namespace")
    assert namespace["metadata"]["name"] == _AGENT_NS
    labels = namespace["metadata"]["labels"]
    for mode in ("enforce", "audit", "warn"):
        assert labels[f"pod-security.kubernetes.io/{mode}"] == "privileged"


def test_agent_pod_spec() -> None:
    docs = _render(_FIRECRACKER)
    daemonset = _by_kind(docs, "DaemonSet")
    spec = daemonset["spec"]["template"]["spec"]
    sandbox = _render(_FIRECRACKER, _PODTEMPLATE_TEMPLATE)[0]["template"]["spec"]
    container = spec["containers"][0]
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    volumes = {v["name"]: v for v in spec["volumes"]}
    env = {e["name"]: e for e in container["env"]}

    assert daemonset["metadata"]["namespace"] == _AGENT_NS
    # The sandbox nodes that Terraform marked for Firecracker, never the
    # sandbox RuntimeClass.
    assert spec["nodeSelector"] == {**sandbox["nodeSelector"], "onyx.app/kvm": "true"}
    assert spec["tolerations"] == [*sandbox["tolerations"], _KVM_TOLERATION]
    assert "runtimeClassName" not in spec
    assert spec["hostPID"] is True
    # The drain watch reads the Node: the token of the agent's own account.
    assert spec["automountServiceAccountToken"] is True
    assert spec["serviceAccountName"] == "onyx-craft-fc-host-agent"
    assert container["securityContext"]["privileged"] is True
    assert container["image"] == "onyxdotapp/craft-fc-host-agent:0.1.0"
    # Host cgroup namespace, so the agent can check VM cgroups on re-adopt.
    assert container["command"] == [
        "nsenter",
        "--target=1",
        "--cgroup",
        "--",
        "/usr/local/bin/host-agent",
    ]
    assert container["resources"]["requests"] == {"cpu": "250m", "memory": "256Mi"}

    # The jailer runs in the host mount namespace: same path on both sides.
    assert mounts["data"]["mountPath"] == "/var/lib/craft-fc"
    assert volumes["data"]["hostPath"] == {
        "path": "/var/lib/craft-fc",
        "type": "DirectoryOrCreate",
    }
    assert volumes["kvm"]["hostPath"] == {"path": "/dev/kvm", "type": "CharDevice"}
    assert volumes["tls"]["secret"]["secretName"] == "host-agent-tls"
    assert mounts["tls"]["readOnly"] is True

    args = container["args"]
    assert "--data-dir=/var/lib/craft-fc" in args
    assert "--listen=:7443" in args
    assert "--client-ca=/etc/craft-fc/tls/ca.crt" in args
    assert "--tls-cert=/etc/craft-fc/tls/tls.crt" in args
    assert "--tls-key=/etc/craft-fc/tls/tls.key" in args
    assert "--uid-base=1000000" in args
    assert "--uid-count=65536" in args
    assert "--dial-ports=3010,3011" in args
    assert "--relay-max-conns=256" in args
    assert "--relay-max-conns-node=2048" in args
    assert "--dial-max-streams=64" in args
    assert "--max-vms=60" in args
    assert "--slice-memory-percent=85" in args
    assert "--starting-mem-divisor=2" in args
    assert not [a for a in args if a.startswith("--client-allowed-sans")]
    # The agent joins $POD_IP and the listen port itself (it brackets IPv6).
    assert not [a for a in args if a.startswith("--advertise-address")]
    assert env["POD_IP"]["valueFrom"]["fieldRef"]["fieldPath"] == "status.podIP"
    # The relays reach sandbox-proxy only on its mTLS relay port.
    assert "--egress-proxy=onyx-sandbox-proxy.onyx.svc.cluster.local:8443" in args
    assert "--egress-proxy-tls-ca=/etc/craft-fc/relay-tls/ca.crt" in args
    assert (
        "--egress-proxy-tls-server-name=onyx-sandbox-proxy.onyx.svc.cluster.local"
        in args
    )
    assert any(a.startswith("--api-server-url=http") for a in args)
    assert env["NODE_NAME"]["valueFrom"]["fieldRef"]["fieldPath"] == "spec.nodeName"
    assert "--watch-node-drain" in args
    # The cluster autoscaler taints a node it removes and does not cordon it.
    assert (
        "--drain-taints=node.kubernetes.io/unschedulable,ToBeDeletedByClusterAutoscaler"
        in args
    )
    assert "--drain-poll-interval=10s" in args
    assert "--scale-down-guard" in args
    assert "--scale-down-guard-grace=10m" in args


def _cluster_rbac(docs: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """ClusterRole rules by name suffix, each checked against its binding."""
    account = _by_kind(docs, "ServiceAccount")
    bindings = {
        d["roleRef"]["name"]: d for d in docs if d["kind"] == "ClusterRoleBinding"
    }
    out: dict[str, list[Any]] = {}
    for role in (d for d in docs if d["kind"] == "ClusterRole"):
        name = role["metadata"]["name"]
        assert bindings.pop(name)["subjects"] == [
            {
                "kind": "ServiceAccount",
                "name": account["metadata"]["name"],
                "namespace": _AGENT_NS,
            }
        ]
        out["node-" + name.rsplit("-node-", 1)[1]] = role["rules"]
    assert not bindings
    return out


def test_node_rbac_is_get_and_patch_nodes_only() -> None:
    docs = _render(_FIRECRACKER)

    assert _by_kind(docs, "ServiceAccount")["metadata"]["namespace"] == _AGENT_NS
    assert _cluster_rbac(docs) == {
        "node-read": [{"apiGroups": [""], "resources": ["nodes"], "verbs": ["get"]}],
        "node-annotate": [
            {"apiGroups": [""], "resources": ["nodes"], "verbs": ["patch"]}
        ],
    }


def test_scale_down_guard_grace_and_off() -> None:
    docs = _render(
        [*_FIRECRACKER, "--set-string", "craft.hostAgent.scaleDownGuard.grace=2m"]
    )
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]
    assert "--scale-down-guard-grace=2m" in args

    docs = _render(
        [*_FIRECRACKER, "--set", "craft.hostAgent.scaleDownGuard.enabled=false"]
    )
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]
    assert _cluster_rbac(docs) == {
        "node-read": [{"apiGroups": [""], "resources": ["nodes"], "verbs": ["get"]}]
    }
    assert not [a for a in args if "scale-down" in a]
    assert "--watch-node-drain" in args


_VAP_API = [
    "--api-versions",
    "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy",
]


def _guard_annotation_keys() -> set[str]:
    guard = (CHART_DIR.parents[3] / "microvm/internal/nodewatch/guard.go").read_text()
    keys = dict(
        re.findall(r'(ScaleDownDisabledKey|GuardOwnerKey)\s*=\s*"([^"]+)"', guard)
    )
    assert len(keys) == 2
    return set(keys.values())


def test_node_patch_policy_allows_only_guard_annotations() -> None:
    """RBAC grants cluster-wide "patch" on nodes; the admission policy limits
    the agent to the annotations that nodewatch.ScaleDownGuard sets."""
    docs = _render([*_FIRECRACKER, *_VAP_API])
    policy = _by_kind(docs, "ValidatingAdmissionPolicy")
    binding = _by_kind(docs, "ValidatingAdmissionPolicyBinding")
    account = _by_kind(docs, "ServiceAccount")["metadata"]["name"]
    spec = policy["spec"]
    variables = {v["name"]: v["expression"] for v in spec["variables"]}
    validations = " ".join(v["expression"] for v in spec["validations"])

    assert binding["spec"] == {
        "policyName": policy["metadata"]["name"],
        "validationActions": ["Deny"],
    }
    assert spec["failurePolicy"] == "Fail"
    assert spec["matchConstraints"]["resourceRules"] == [
        {
            "apiGroups": [""],
            "apiVersions": ["*"],
            "operations": ["UPDATE"],
            "resources": ["nodes"],
        }
    ]
    assert spec["matchConditions"][0]["expression"] == (
        f"request.userInfo.username == 'system:serviceaccount:{_AGENT_NS}:{account}'"
    )
    assert set(re.findall(r"'([^']+)'", variables["allowed"])) == (
        _guard_annotation_keys()
    )
    for field in ("spec", "labels", "finalizers", "ownerReferences"):
        assert field in validations
    assert "authentication.kubernetes.io/node-name" in variables["nodeName"]


@pytest.mark.parametrize(
    "extra_args",
    [
        [],
        [*_VAP_API, "--set", "craft.hostAgent.scaleDownGuard.enabled=false"],
    ],
)
def test_node_patch_policy_needs_api_and_guard(extra_args: list[str]) -> None:
    kinds = {d["kind"] for d in _render([*_FIRECRACKER, *extra_args])}
    assert not kinds & {
        "ValidatingAdmissionPolicy",
        "ValidatingAdmissionPolicyBinding",
    }


def test_scale_down_guard_without_drain_watch_can_read_nodes() -> None:
    docs = _render([*_FIRECRACKER, "--set", "craft.hostAgent.drainWatch.enabled=false"])
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]

    # The guard reads the Node before it patches it.
    assert set(_cluster_rbac(docs)) == {"node-read", "node-annotate"}
    assert "--scale-down-guard" in args
    assert not [a for a in args if "drain" in a]


def test_drain_watch_and_guard_off_keep_only_the_egress_ca_rbac() -> None:
    docs = _render(
        [
            *_FIRECRACKER,
            "--set",
            "craft.hostAgent.drainWatch.enabled=false",
            "--set",
            "craft.hostAgent.scaleDownGuard.enabled=false",
        ]
    )
    kinds = {d["kind"] for d in docs}
    spec = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]
    args = spec["containers"][0]["args"]

    assert not kinds & {"ClusterRole", "ClusterRoleBinding"}
    assert {"ServiceAccount", "Role", "RoleBinding"} <= kinds
    assert spec["automountServiceAccountToken"] is True
    assert not [a for a in args if "drain" in a or "scale-down" in a]


def test_drain_watch_guard_and_egress_ca_off_have_no_rbac() -> None:
    docs = _render(
        [
            *_FIRECRACKER,
            "--set",
            "craft.hostAgent.drainWatch.enabled=false",
            "--set",
            "craft.hostAgent.scaleDownGuard.enabled=false",
            "--set",
            "craft.hostAgent.egressCA.enabled=false",
        ]
    )
    kinds = {d["kind"] for d in docs}
    spec = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]
    args = spec["containers"][0]["args"]

    assert not kinds & {
        "ServiceAccount",
        "ClusterRole",
        "ClusterRoleBinding",
        "Role",
        "RoleBinding",
    }
    assert spec["automountServiceAccountToken"] is False
    assert "serviceAccountName" not in spec
    assert not [a for a in args if "drain" in a or "egress-ca" in a]


def test_egress_ca_is_read_from_the_sandbox_proxy_configmap() -> None:
    docs = _render(_FIRECRACKER)
    account = _by_kind(docs, "ServiceAccount")
    role = _by_kind(docs, "Role")
    binding = _by_kind(docs, "RoleBinding")
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]

    # sandbox-proxy writes the public CA into SANDBOX_NAMESPACE.
    assert role["metadata"]["namespace"] == "onyx-sandboxes"
    assert role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["configmaps"],
            "resourceNames": ["sandbox-proxy-ca-bundle"],
            "verbs": ["get"],
        }
    ]
    assert binding["metadata"]["namespace"] == "onyx-sandboxes"
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "Role",
        "name": role["metadata"]["name"],
    }
    assert binding["subjects"] == [
        {
            "kind": "ServiceAccount",
            "name": account["metadata"]["name"],
            "namespace": _AGENT_NS,
        }
    ]
    assert "--egress-ca-configmap=onyx-sandboxes/sandbox-proxy-ca-bundle:ca.crt" in args
    assert not [a for a in args if a.startswith("--egress-ca=")]


def test_egress_ca_overrides() -> None:
    docs = _render(
        [
            *_FIRECRACKER,
            "--set-string",
            "configMap.SANDBOX_PROXY_CA_CONFIGMAP=proxy-ca",
        ]
    )
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]
    assert "--egress-ca-configmap=onyx-sandboxes/proxy-ca:ca.crt" in args
    assert _by_kind(docs, "Role")["rules"][0]["resourceNames"] == ["proxy-ca"]

    docs = _render(
        [
            *_FIRECRACKER,
            "--set-string",
            "craft.hostAgent.egressCA.namespace=proxy-ns",
            "--set-string",
            "craft.hostAgent.egressCA.configMapName=my-ca",
            "--set-string",
            "craft.hostAgent.egressCA.key=root.pem",
        ]
    )
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]
    role = _by_kind(docs, "Role")
    assert "--egress-ca-configmap=proxy-ns/my-ca:root.pem" in args
    assert role["metadata"]["namespace"] == "proxy-ns"
    assert role["rules"][0]["resourceNames"] == ["my-ca"]


def test_rootfs_image_copies_the_drive_into_the_rootfs_dir() -> None:
    docs = _render(
        [
            *_FIRECRACKER,
            "--set-string",
            "craft.hostAgent.rootfs.image.tag=rootfs-0.1.0",
            "--set-string",
            "configMap.SANDBOX_FC_TEMPLATE=v5.1.0",
            "--set-string",
            "craft.hostAgent.dataDir=/data/craft-fc",
        ]
    )
    spec = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]
    init = spec["initContainers"]
    agent = spec["containers"][0]

    assert [c["name"] for c in init] == ["rootfs"]
    assert init[0]["image"] == "onyxdotapp/craft-fc-artifacts:rootfs-0.1.0"
    # The image's entrypoint is its install script; the argument is the target.
    assert "command" not in init[0]
    assert init[0]["args"] == ["/data/craft-fc/rootfs"]
    assert init[0]["volumeMounts"] == [{"name": "data", "mountPath": "/data/craft-fc"}]
    security = init[0]["securityContext"]
    assert security["capabilities"] == {"drop": ["ALL"]}
    assert security["allowPrivilegeEscalation"] is False
    assert security["readOnlyRootFilesystem"] is True
    assert "privileged" not in security
    assert "--rootfs-dir=/data/craft-fc/rootfs" in agent["args"]
    assert "--data-dir=/data/craft-fc" in agent["args"]


def test_drain_watch_overrides() -> None:
    docs = _render(
        [
            *_FIRECRACKER,
            "--set-string",
            "craft.hostAgent.drainWatch.taints=node.kubernetes.io/unschedulable\\,karpenter.sh/disrupted",
            "--set-string",
            "craft.hostAgent.drainWatch.pollInterval=30s",
        ]
    )
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]

    assert (
        "--drain-taints=node.kubernetes.io/unschedulable,karpenter.sh/disrupted" in args
    )
    assert "--drain-poll-interval=30s" in args


def test_registration_secret_is_copied_into_agent_namespace() -> None:
    docs = _render(_FIRECRACKER)
    secret = _by_kind(docs, "Secret")
    container = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0]
    ref = next(
        e for e in container["env"] if e["name"] == "SANDBOX_NODE_REGISTRATION_SECRET"
    )

    assert secret["metadata"]["namespace"] == _AGENT_NS
    assert secret["stringData"] == {"sandbox_node_registration_secret": _REG_VALUE}
    assert ref["valueFrom"]["secretKeyRef"] == {
        "name": secret["metadata"]["name"],
        "key": "sandbox_node_registration_secret",
    }


def test_registration_existing_secret_is_not_copied() -> None:
    docs = _render(
        [
            *_FIRECRACKER,
            "--set-string",
            "craft.hostAgent.registrationExistingSecret=agent-reg",
        ]
    )
    container = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0]
    ref = next(
        e for e in container["env"] if e["name"] == "SANDBOX_NODE_REGISTRATION_SECRET"
    )

    assert not [d for d in docs if d["kind"] == "Secret"]
    assert ref["valueFrom"]["secretKeyRef"]["name"] == "agent-reg"


def test_agent_overrides() -> None:
    docs = _render(
        [
            *_FIRECRACKER,
            "--set-string",
            "craft.hostAgent.nodeSelector.pool=fc",
            "--set",
            "craft.hostAgent.createNamespace=false",
            "--set",
            "craft.hostAgent.uidBase=2000000",
            "--set",
            "craft.hostAgent.relayMaxConns=64",
            "--set-string",
            "craft.hostAgent.apiServerUrl=https://api.example",
            "--set",
            "craft.hostAgent.dialMaxStreams=8",
            "--set-string",
            "craft.hostAgent.clientAllowedSans=spiffe://onyx/api-server",
            "--set-string",
            "craft.hostAgent.advertiseAddress=agent.example:7443",
        ]
    )
    spec = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]
    args = spec["containers"][0]["args"]

    assert not [d for d in docs if d["kind"] == "Namespace"]
    assert spec["nodeSelector"] == {"pool": "fc"}
    assert "--uid-base=2000000" in args
    assert "--relay-max-conns=64" in args
    assert "--api-server-url=https://api.example" in args
    assert "--dial-max-streams=8" in args
    assert "--client-allowed-sans=spiffe://onyx/api-server" in args
    assert "--advertise-address=agent.example:7443" in args


@pytest.mark.parametrize(
    ("key", "flag"),
    [("maxVms", "max-vms"), ("sliceMemoryPercent", "slice-memory-percent")],
)
@pytest.mark.parametrize("value", ["0", "90"])
def test_override_keeps_zero(key: str, flag: str, value: str) -> None:
    docs = _render([*_FIRECRACKER, "--set", f"craft.hostAgent.{key}={value}"])
    args = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0][
        "args"
    ]

    assert f"--{flag}={value}" in args


def test_headless_service_targets_agent_pods() -> None:
    docs = _render(_FIRECRACKER)
    service = _by_kind(docs, "Service")
    pod_labels = _by_kind(docs, "DaemonSet")["spec"]["template"]["metadata"]["labels"]

    assert service["metadata"]["namespace"] == _AGENT_NS
    assert service["spec"]["clusterIP"] == "None"
    assert service["spec"]["selector"].items() <= pod_labels.items()
    assert service["spec"]["ports"][0]["port"] == 7443


def test_agent_pods_reach_the_proxy_relay_port() -> None:
    policy = _render(_FIRECRACKER, _PROXY_POLICY_TEMPLATE)[0]
    plain, relay = policy["spec"]["ingress"]
    pod_labels = _by_kind(_render(_FIRECRACKER), "DaemonSet")["spec"]["template"][
        "metadata"
    ]["labels"]

    # Pod sandboxes keep the plain port. Agent pods get the mTLS port, and
    # the plain port stays open to agents that have not rolled yet.
    assert plain["from"][0] == {"namespaceSelector": _ns_selector("onyx-sandboxes")}
    assert plain["from"][1]["namespaceSelector"] == _ns_selector(_AGENT_NS)
    assert plain["ports"] == [{"protocol": "TCP", "port": 8080}]
    (agent,) = relay["from"]
    assert agent["namespaceSelector"] == _ns_selector(_AGENT_NS)
    assert agent["podSelector"]["matchLabels"].items() <= pod_labels.items()
    assert relay["ports"] == [{"protocol": "TCP", "port": 8443}]


def test_relay_tls_off_keeps_the_plain_proxy_port() -> None:
    args = [*_FIRECRACKER, "--set", "craft.hostAgent.relayTls.enabled=false"]
    sources = _proxy_ingress_sources(args)
    container = _by_kind(_render(args), "DaemonSet")["spec"]["template"]["spec"][
        "containers"
    ][0]

    assert sources[0] == {"namespaceSelector": _ns_selector("onyx-sandboxes")}
    assert sources[1]["namespaceSelector"] == _ns_selector(_AGENT_NS)
    assert len(sources) == 2
    assert len(_render(args, _PROXY_POLICY_TEMPLATE)[0]["spec"]["ingress"]) == 1
    assert (
        "--egress-proxy=onyx-sandbox-proxy.onyx.svc.cluster.local:8080"
        in container["args"]
    )
    assert not [a for a in container["args"] if a.startswith("--egress-proxy-tls")]
    assert "relay-tls" not in {m["name"] for m in container["volumeMounts"]}


def test_only_agent_clients_reach_agent_listener() -> None:
    policy = _by_kind(_render(_FIRECRACKER), "NetworkPolicy")
    rule = policy["spec"]["ingress"][0]

    assert policy["metadata"]["namespace"] == _AGENT_NS
    assert policy["spec"]["policyTypes"] == ["Ingress"]
    assert rule["from"] == [
        {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": "onyx"}
            },
            "podSelector": {"matchLabels": {"app": app}},
        }
        for app in (
            "api-server",
            "celery-worker-heavy",
            "celery-worker-scheduled-tasks",
        )
    ]
    assert rule["ports"] == [{"protocol": "TCP", "port": 7443}]


@pytest.mark.parametrize(
    ("extra_args", "message"),
    [
        (
            ["--set-string", "craft.hostAgent.tls.existingSecret="],
            "craft.hostAgent.tls.existingSecret",
        ),
        (
            ["--set", "auth.sandboxNodeRegistration.enabled=false"],
            "auth.sandboxNodeRegistration.enabled",
        ),
        (
            ["--set-string", "auth.sandboxNodeRegistration.existingSecret=reg"],
            "craft.hostAgent.registrationExistingSecret",
        ),
        (
            [
                "--set-string",
                "auth.sandboxNodeRegistration.values.sandbox_node_registration_secret="
                + "x" * 31,
            ],
            "must be at least 32 characters",
        ),
        (
            ["--set-string", "craft.hostAgent.sliceMemoryPercent=85%"],
            "sliceMemoryPercent",
        ),
        (["--set", "craft.hostAgent.sliceMemoryPercent=0.85"], "sliceMemoryPercent"),
        (["--set", "craft.hostAgent.sliceMemoryPercent=5"], "sliceMemoryPercent"),
        (["--set", "craft.hostAgent.sliceMemoryPercent=101"], "sliceMemoryPercent"),
        (
            ["--set-string", "craft.hostAgent.sliceMemoryPercent=0100"],
            "sliceMemoryPercent",
        ),
        (["--set-string", "global.version=latest"], "needs a pinned"),
        (
            ["--set-string", "craft.hostAgent.namespace=onyx"],
            "craft.hostAgent.namespace",
        ),
        (["--set", "craft.sandboxRuntime=kata"], "craft.sandboxRuntime"),
        (
            ["--set-string", "craft.hostAgent.client.existingSecret="],
            "craft.hostAgent.client.existingSecret",
        ),
    ],
)
def test_firecracker_fails_closed(extra_args: list[str], message: str) -> None:
    result = render_chart([*_FIRECRACKER, *extra_args, "--show-only", _TEMPLATE])
    assert result.returncode != 0
    assert message in result.stderr


def test_registration_key_follows_secret_keys() -> None:
    """A secretKeys override changes the key the api_server reads; the agent
    copy and its secretKeyRef must use the same key."""
    docs = _render(
        [
            *_FIRECRACKER,
            "--set-string",
            "auth.sandboxNodeRegistration.secretKeys.SANDBOX_NODE_REGISTRATION_SECRET=custom_key",
            "--set-string",
            f"auth.sandboxNodeRegistration.values.custom_key={_REG_VALUE}",
        ]
    )
    secret = _by_kind(docs, "Secret")
    container = _by_kind(docs, "DaemonSet")["spec"]["template"]["spec"]["containers"][0]
    ref = next(
        e for e in container["env"] if e["name"] == "SANDBOX_NODE_REGISTRATION_SECRET"
    )

    assert secret["stringData"] == {"custom_key": _REG_VALUE}
    assert ref["valueFrom"]["secretKeyRef"]["key"] == "custom_key"


def test_image_pull_secrets_come_from_agent_values() -> None:
    """Release pull secrets live in the release namespace, so the agent pods
    use only craft.hostAgent.imagePullSecrets (in the agent namespace)."""
    release_only = _by_kind(
        _render([*_FIRECRACKER, "--set", "imagePullSecrets[0].name=release-cred"]),
        "DaemonSet",
    )["spec"]["template"]["spec"]
    assert "imagePullSecrets" not in release_only

    agent = _by_kind(
        _render(
            [
                *_FIRECRACKER,
                "--set",
                "craft.hostAgent.imagePullSecrets[0].name=agent-cred",
            ]
        ),
        "DaemonSet",
    )["spec"]["template"]["spec"]
    assert agent["imagePullSecrets"] == [{"name": "agent-cred"}]


def _client_container(
    extra_args: list[str], template: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(pod spec, first container) of a Deployment template."""
    spec = _render(extra_args, template)[0]["spec"]["template"]["spec"]
    return spec, spec["containers"][0]


@pytest.mark.parametrize("template", _CLIENT_TEMPLATES)
def test_agent_clients_get_mtls_files(template: str) -> None:
    """The env names match backend/onyx/microvm/configs.py; the files come
    from craft.hostAgent.client.existingSecret."""
    spec, container = _client_container(
        [
            *_FIRECRACKER,
            "--set-string",
            "craft.hostAgent.client.tlsServerName=agent.onyx.internal",
        ],
        template,
    )
    env = {e["name"]: e.get("value") for e in container["env"]}
    mounts = {m["name"]: m for m in container["volumeMounts"]}
    volumes = {v["name"]: v for v in spec["volumes"]}

    assert env["SANDBOX_FC_AGENT_CLIENT_CERT_PATH"] == f"{_CLIENT_DIR}/tls.crt"
    assert env["SANDBOX_FC_AGENT_CLIENT_KEY_PATH"] == f"{_CLIENT_DIR}/tls.key"
    assert env["SANDBOX_FC_AGENT_CA_PATH"] == f"{_CLIENT_DIR}/ca.crt"
    assert env["SANDBOX_FC_AGENT_TLS_SERVER_NAME"] == "agent.onyx.internal"
    assert mounts["craft-fc-agent-client"] == {
        "name": "craft-fc-agent-client",
        "mountPath": _CLIENT_DIR,
        "readOnly": True,
    }
    assert volumes["craft-fc-agent-client"]["secret"]["secretName"] == "agent-client"


@pytest.mark.parametrize("template", _CLIENT_TEMPLATES)
def test_agent_client_keeps_pod_volumes(template: str) -> None:
    values = template.removeprefix("templates/").removesuffix(".yaml")
    key = {
        "api-deployment": "api",
        "celery-worker-heavy": "celery_worker_heavy",
        "celery-worker-scheduled-tasks": "celery_worker_scheduled_tasks",
    }[values]
    spec, container = _client_container(
        [
            *_FIRECRACKER,
            "--set",
            f"{key}.volumes[0].name=extra",
            "--set",
            f"{key}.volumes[0].emptyDir.medium=Memory",
            "--set",
            f"{key}.volumeMounts[0].name=extra",
            "--set",
            f"{key}.volumeMounts[0].mountPath=/extra",
        ],
        template,
    )
    assert {"extra", "craft-fc-agent-client"} <= {v["name"] for v in spec["volumes"]}
    assert {"extra", "craft-fc-agent-client"} <= {
        m["name"] for m in container["volumeMounts"]
    }


@pytest.mark.parametrize("template", _CLIENT_TEMPLATES)
def test_pod_runtime_has_no_agent_client(template: str) -> None:
    spec, container = _client_container([], template)
    env_names = {e["name"] for e in container.get("env", [])}

    assert not {n for n in env_names if n.startswith("SANDBOX_FC_AGENT_")}
    assert "craft-fc-agent-client" not in {v["name"] for v in spec.get("volumes", [])}


def _daemonset_spec(extra_args: list[str], template: str) -> dict[str, Any]:
    return _by_kind(_render(extra_args, template), "DaemonSet")["spec"]["template"][
        "spec"
    ]


def test_only_agent_and_preflight_tolerate_the_kvm_taint() -> None:
    args = [*_FIRECRACKER, "--set", "craft.firecrackerPreflight.enabled=true"]
    agent = _daemonset_spec(args, _TEMPLATE)
    preflight = _daemonset_spec(args, _PREFLIGHT_TEMPLATE)
    prepuller = _daemonset_spec(args, _PREPULLER_TEMPLATE)
    sandbox = _render(args, _PODTEMPLATE_TEMPLATE)[0]["template"]["spec"]

    assert _KVM_TOLERATION in agent["tolerations"]
    assert _KVM_TOLERATION in preflight["tolerations"]
    # The preflight checks only the Firecracker nodes, not a pod sandbox group.
    assert preflight["nodeSelector"] == {
        "onyx.app/workload": "sandbox",
        "onyx.app/kvm": "true",
    }
    for spec in (sandbox, prepuller):
        assert spec["tolerations"] == [
            {
                "key": "workload",
                "operator": "Equal",
                "value": "sandbox",
                "effect": "NoSchedule",
            }
        ]
        assert "onyx.app/kvm" not in spec["nodeSelector"]


def test_agent_kvm_toleration_is_not_doubled() -> None:
    args = [
        *_FIRECRACKER,
        "--set-json",
        f"craft.hostAgent.tolerations=[{json.dumps(_KVM_TOLERATION)}]",
    ]
    assert _daemonset_spec(args, _TEMPLATE)["tolerations"] == [_KVM_TOLERATION]
    # An explicit agent list still gets the KVM toleration.
    custom = {"key": "dedicated", "operator": "Equal", "value": "fc"}
    custom_args = [
        *_FIRECRACKER,
        "--set-json",
        f"craft.hostAgent.tolerations=[{json.dumps(custom)}]",
    ]
    assert _daemonset_spec(custom_args, _TEMPLATE)["tolerations"] == [
        custom,
        _KVM_TOLERATION,
    ]
    # A KVM-key toleration with another effect does not cover NoSchedule.
    no_execute = {"key": "onyx.app/kvm", "operator": "Exists", "effect": "NoExecute"}
    no_execute_args = [
        *_FIRECRACKER,
        "--set-json",
        f"craft.hostAgent.tolerations=[{json.dumps(no_execute)}]",
    ]
    assert _daemonset_spec(no_execute_args, _TEMPLATE)["tolerations"] == [
        no_execute,
        _KVM_TOLERATION,
    ]
    preflight_args = [
        *_FIRECRACKER,
        "--set",
        "craft.firecrackerPreflight.enabled=true",
        "--set-json",
        'sandboxPod.tolerations=[{"key":"workload","operator":"Exists"}]',
    ]
    assert _daemonset_spec(preflight_args, _PREFLIGHT_TEMPLATE)["tolerations"] == [
        {"key": "workload", "operator": "Exists"},
        _KVM_TOLERATION,
    ]


@pytest.mark.parametrize(
    "toleration",
    [
        {"operator": "Exists"},
        {"operator": "Exists", "effect": "NoSchedule"},
        {"key": "onyx.app/kvm", "operator": "Exists"},
    ],
)
def test_sandbox_pods_may_not_tolerate_the_kvm_taint(
    toleration: dict[str, str],
) -> None:
    tolerations = json.dumps([toleration])
    result = render_chart(
        [
            *_FIRECRACKER,
            "--set-json",
            f"sandboxPod.tolerations={tolerations}",
            "--show-only",
            _PODTEMPLATE_TEMPLATE,
        ]
    )
    assert result.returncode != 0
    assert "must not tolerate the onyx.app/kvm taint" in result.stderr


def test_pod_runtime_keeps_sandbox_tolerations_as_set() -> None:
    sandbox = _render(
        ["--set-json", 'sandboxPod.tolerations=[{"operator":"Exists"}]'],
        _PODTEMPLATE_TEMPLATE,
    )[0]["template"]["spec"]
    assert sandbox["tolerations"] == [{"operator": "Exists"}]
