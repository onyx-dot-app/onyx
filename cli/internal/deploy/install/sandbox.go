package install

import (
	"crypto/rand"
	"encoding/hex"
	"os"

	"github.com/onyx-dot-app/onyx/cli/internal/version"
)

// Chat sandbox constants, pinned to match the sandbox overlay's external
// declarations and the backend's configs. Running installs use these names.
const (
	defaultSandboxNetwork = "onyx_craft_sandbox"
	sandboxProxyCAVolume  = "sandbox_proxy_ca"
)

// sandboxNetworkName honors the same env override install.sh does.
func sandboxNetworkName() string {
	if n := os.Getenv("SANDBOX_DOCKER_NETWORK"); n != "" {
		return n
	}
	return defaultSandboxNetwork
}

// randomHex returns n random bytes hex-encoded (install.sh: openssl rand -hex n).
func randomHex(n int) string {
	buf := make([]byte, n)
	if _, err := rand.Read(buf); err != nil {
		// crypto/rand failure means the platform's entropy source is broken;
		// panicking beats silently generating weak secrets.
		panic(err)
	}
	return hex.EncodeToString(buf)
}

// dropCraftEnv deletes ENABLE_CRAFT, the switch of the removed Craft feature.
func (in *installer) dropCraftEnv(env string) string {
	out := UnsetVar(env, "ENABLE_CRAFT")
	if out != env {
		in.infof("Removed ENABLE_CRAFT from .env (Onyx Craft was removed)")
	}
	return out
}

// sandboxContainersMinVersion is the first release with the craft-runtime
// container image that the chat sandbox overlay runs.
var sandboxContainersMinVersion = version.Semver{Major: 6, Minor: 0, Patch: 0}

// applySandboxEnv records --sandbox-docker-runtime in .env and prints the
// chat sandbox notes. The overlay sets every other sandbox variable.
func (in *installer) applySandboxEnv(env, tag string) string {
	if !in.sandbox {
		return env
	}
	if runtime := in.opts.SandboxDockerRuntime; runtime != "" {
		env = SetVarUncomment(env, "SANDBOX_DOCKER_RUNTIME", runtime)
		in.warnf("SANDBOX_DOCKER_RUNTIME=%s: install it and register it with Docker first. The sandbox firewall is not yet validated under it.", runtime)
	}
	in.successf("Chat sandbox containers enabled (docker-compose.sandbox.yml)")
	in.plainf("%s", sandboxSecurityWarning)
	if v, ok := version.Parse(tag); ok && v.LessThan(sandboxContainersMinVersion) {
		in.warnf("Image tag %s predates chat sandbox containers (v6.0.0+); the sandbox image will not exist.", tag)
	}
	return env
}

// sandboxSecurityWarning is printed when the chat sandbox overlay is on.
const sandboxSecurityWarning = `⚠  Chat sandbox containers: api_server and background bind-mount
⚠  /var/run/docker.sock (RW = root on host on compromise);
⚠  sandbox-proxy bind-mounts it RO. Only enable on hosts you fully
⚠  control. On EC2, IMDSv2 alone does not stop containers from
⚠  reading instance metadata: also set HttpPutResponseHopLimit=1, or
⚠  drop bridge traffic to 169.254.169.254 in the DOCKER-USER chain.`
