"""The pod spec and the Docker create arguments of harness sandboxes."""

from unittest.mock import MagicMock, call, patch
from uuid import uuid4

import pytest
from docker import APIClient
from kubernetes import client
from kubernetes.client.rest import ApiException
from pydantic import SecretStr

from onyx.server.features.sandbox.container.docker_runtime import (
    build_harness_container_kwargs,
)
from onyx.server.features.sandbox.container.models import (
    ContainerSpec,
    DaemonCredentials,
)
from onyx.server.features.sandbox.container.pod_runtime import (
    PodRuntime,
    daemon_secret_name,
)
from onyx.server.features.sandbox.labels import (
    LABEL_DOCKER_COMPONENT,
    LABEL_DOCKER_NETWORK,
    LABEL_K8S_COMPONENT,
    LABEL_PROVISIONING_ATTEMPT,
    LABEL_SANDBOX_ID,
    LABEL_SANDBOX_KIND,
    LABEL_TENANT_ID,
    is_harness_resource,
)

_DAEMON_ARGS = [
    "--listen",
    "tcp:0.0.0.0:8052",
    "--key-file",
    "/run/craft-fc/daemon/key",
    "--tls-cert",
    "/run/craft-fc/daemon/tls.crt",
    "--tls-key",
    "/run/craft-fc/daemon/tls.key",
]


def _spec() -> ContainerSpec:
    sandbox_id = uuid4()
    return ContainerSpec(
        tenant_id="tenant_a",
        sandbox_id=sandbox_id,
        attempt=3,
        name=f"harness-{sandbox_id}-3",
    )


def _template() -> client.V1PodTemplate:
    return client.V1PodTemplate(
        metadata=client.V1ObjectMeta(name="harness-sandbox-pod"),
        template=client.V1PodTemplateSpec(
            metadata=client.V1ObjectMeta(
                labels={LABEL_K8S_COMPONENT: "sandbox", "from-template": "yes"}
            ),
            spec=client.V1PodSpec(
                runtime_class_name="gvisor",
                restart_policy="Never",
                init_containers=[
                    client.V1Container(name="sandbox-init", image="img:container")
                ],
                containers=[
                    client.V1Container(
                        name="sandbox",
                        image="img:container",
                        volume_mounts=[
                            client.V1VolumeMount(name="ca", mount_path="/sandbox-ca")
                        ],
                    )
                ],
                volumes=[client.V1Volume(name="ca")],
            ),
        ),
    )


def test_the_pod_overlay_sets_the_daemon_contract() -> None:
    core_api = MagicMock(spec=client.CoreV1Api)
    core_api.read_namespaced_pod_template.return_value = _template()
    runtime = PodRuntime(
        core_api=core_api,
        namespace="sandboxes",
        template_name="harness-sandbox-pod",
        proxy_host="10.0.0.9",
    )
    spec = _spec()

    pod = runtime.build_pod(spec)

    labels = pod.metadata.labels
    assert labels["from-template"] == "yes"
    assert labels[LABEL_SANDBOX_ID] == str(spec.sandbox_id)
    assert labels[LABEL_TENANT_ID] == "tenant_a"
    assert labels[LABEL_PROVISIONING_ATTEMPT] == "3"
    assert is_harness_resource(labels)
    assert pod.metadata.name == spec.name
    assert pod.metadata.namespace == "sandboxes"

    pod_spec = pod.spec
    # The template keeps scheduling and the runtime class; the overlay owns
    # the restart policy and the proxy hostAlias.
    assert pod_spec.runtime_class_name == "gvisor"
    assert pod_spec.restart_policy == "Always"
    assert pod_spec.automount_service_account_token is False
    [alias] = pod_spec.host_aliases
    assert alias.ip == "10.0.0.9" and alias.hostnames == ["sandbox-proxy"]

    [daemon] = pod_spec.containers
    assert daemon.command == ["/usr/local/bin/sandbox-entrypoint"]
    assert daemon.args == _DAEMON_ARGS
    assert [p.container_port for p in daemon.ports] == [8052]
    assert daemon.readiness_probe.tcp_socket.port == 8052
    assert daemon.resources.requests == {
        "cpu": "1000m",
        "memory": "2Gi",
        "ephemeral-storage": "5Gi",
    }
    assert daemon.resources.limits == {
        "cpu": "2000m",
        "memory": "10Gi",
        "ephemeral-storage": "20Gi",
    }
    mounts = {m.name: m for m in daemon.volume_mounts}
    assert mounts["ca"].mount_path == "/sandbox-ca"
    assert mounts["daemon-files"].mount_path == "/run/craft-fc/daemon"
    assert mounts["daemon-files"].read_only is True
    assert mounts["workspaces"].mount_path == "/home/onyx/workspaces"
    volumes = {v.name: v for v in pod_spec.volumes}
    assert volumes["workspaces"].empty_dir is not None
    secret = volumes["daemon-files"].secret
    assert secret.secret_name == daemon_secret_name(spec.name)
    assert secret.default_mode == 0o440
    assert {item.key for item in secret.items} == {"key", "tls.crt", "tls.key"}

    template_spec = core_api.read_namespaced_pod_template.return_value.template.spec
    assert template_spec.restart_policy == "Never"
    assert template_spec.containers[0].args is None


def _pod_creation_api(spec: ContainerSpec) -> MagicMock:
    core_api = MagicMock(spec=client.CoreV1Api)
    core_api.read_namespaced_pod_template.return_value = _template()
    core_api.create_namespaced_secret.return_value = client.V1Secret(
        metadata=client.V1ObjectMeta(
            name=daemon_secret_name(spec.name),
            uid="created-secret",
            resource_version="1",
        )
    )
    core_api.create_namespaced_pod.return_value = client.V1Pod(
        metadata=client.V1ObjectMeta(name=spec.name, uid="created-pod")
    )
    return core_api


def _delete_created(name: str, uid: str) -> object:
    return call(
        name=name,
        namespace="sandboxes",
        body=client.V1DeleteOptions(
            grace_period_seconds=0, preconditions=client.V1Preconditions(uid=uid)
        ),
    )


_CREDENTIALS = DaemonCredentials(
    key=SecretStr("daemon-key"),
    cert_pem="certificate",
    private_key_pem=SecretStr("tls-key"),
)


@pytest.mark.parametrize("pod_replaced", [False, True])
def test_pod_readiness_failure_retries_uid_scoped_cleanup(pod_replaced: bool) -> None:
    spec = _spec()
    core_api = _pod_creation_api(spec)
    core_api.delete_namespaced_pod.side_effect = [
        ApiException(status=503),
        ApiException(status=409) if pod_replaced else None,
    ]
    core_api.delete_namespaced_secret.side_effect = [ApiException(status=503), None]
    runtime = PodRuntime(core_api=core_api, namespace="sandboxes", proxy_host="")

    with (
        patch.object(runtime, "_wait_for_pod_ready", return_value=False),
        pytest.raises(TimeoutError, match="did not become ready"),
    ):
        runtime.create(spec, _CREDENTIALS, deadline=0.0)

    assert (
        core_api.delete_namespaced_pod.call_args_list
        == [_delete_created(spec.name, "created-pod")] * 2
    )
    if pod_replaced:
        core_api.delete_namespaced_secret.assert_not_called()
    else:
        assert (
            core_api.delete_namespaced_secret.call_args_list
            == [_delete_created(daemon_secret_name(spec.name), "created-secret")] * 2
        )


def test_pod_create_conflict_rolls_back_only_the_created_secret() -> None:
    spec = _spec()
    core_api = _pod_creation_api(spec)
    conflict = ApiException(status=409)
    core_api.create_namespaced_pod.side_effect = conflict
    runtime = PodRuntime(core_api=core_api, namespace="sandboxes", proxy_host="")

    with pytest.raises(ApiException) as raised:
        runtime.create(spec, _CREDENTIALS, deadline=0.0)

    assert raised.value is conflict
    core_api.delete_namespaced_pod.assert_not_called()
    assert core_api.delete_namespaced_secret.call_args == _delete_created(
        daemon_secret_name(spec.name), "created-secret"
    )


def test_the_docker_container_is_hardened_and_labeled() -> None:
    spec = _spec()

    with APIClient(base_url="http://127.0.0.1:2375", version="1.44") as api:
        kwargs = build_harness_container_kwargs(
            api,
            spec,
            image="img:container",
            network="onyx_craft_sandbox",
            proxy_host="sandbox-proxy",
            proxy_ca_volume="sandbox_proxy_ca",
            memory_limit="2g",
            cpu_limit=1.5,
            pids_limit=2048,
            oci_runtime="",
            publish_daemon_port=False,
            compose_project="onyx",
        )

    assert kwargs["name"] == spec.name
    assert kwargs["entrypoint"] == ["/usr/local/bin/firewall-init"]
    assert kwargs["command"] == ["/usr/local/bin/sandbox-entrypoint", *_DAEMON_ARGS]
    assert kwargs["user"] == "0:0"
    host = kwargs["host_config"]
    assert host["CapDrop"] == ["ALL"]
    assert sorted(host["CapAdd"]) == [
        "CHOWN",
        "NET_ADMIN",
        "SETGID",
        "SETPCAP",
        "SETUID",
    ]
    assert host["SecurityOpt"] == ["no-new-privileges:true"]
    assert host.get("Privileged", False) is False
    assert host["NetworkMode"] == "onyx_craft_sandbox"
    assert kwargs["networking_config"] == {"onyx_craft_sandbox": None}
    assert host["Memory"] == 2 * 1024**3
    assert host["NanoCpus"] == 1_500_000_000
    assert host["PidsLimit"] == 2048
    assert host["RestartPolicy"] == {"Name": "unless-stopped"}
    assert host["ShmSize"] == 1024**3
    assert host["ReadonlyRootfs"] is False
    assert "/tmp" in host["Tmpfs"]
    assert "Runtime" not in host
    assert "PortBindings" not in host
    assert kwargs["ports"] is None
    # Only the proxy CA, read-only: no Docker socket, no host paths.
    assert host["Binds"] == ["sandbox_proxy_ca:/sandbox-ca:ro"]
    assert kwargs["volumes"] == ["/sandbox-ca"]
    env = kwargs["environment"]
    assert env["SANDBOX_PROXY_HOST"] == "sandbox-proxy"
    assert env["SANDBOX_PROXY_BOOTSTRAP_MODE"] == "entrypoint"
    assert env["HTTPS_PROXY"].startswith("http://sandbox-proxy:")
    labels = kwargs["labels"]
    assert labels[LABEL_DOCKER_COMPONENT] == "craft-sandbox"
    assert labels[LABEL_DOCKER_NETWORK] == "onyx_craft_sandbox"
    assert labels[LABEL_SANDBOX_KIND] == "harness"
    assert labels[LABEL_PROVISIONING_ATTEMPT] == "3"
    assert labels["com.docker.compose.project"] == "onyx"


def test_docker_options_for_gvisor_and_host_run_dev() -> None:
    with APIClient(base_url="http://127.0.0.1:2375", version="1.44") as api:
        kwargs = build_harness_container_kwargs(
            api,
            _spec(),
            image="img:container",
            network="net",
            proxy_host="sandbox-proxy",
            proxy_ca_volume="ca",
            memory_limit="2g",
            cpu_limit=1.0,
            pids_limit=512,
            oci_runtime="runsc",
            publish_daemon_port=True,
            compose_project=None,
        )

    host = kwargs["host_config"]
    assert host["Runtime"] == "runsc"
    assert host["PortBindings"] == {
        "8052/tcp": [{"HostIp": "127.0.0.1", "HostPort": ""}]
    }
    assert kwargs["ports"] == [(8052, "tcp")]
    assert "com.docker.compose.project" not in kwargs["labels"]
