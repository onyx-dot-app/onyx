variable "BASE_IMAGE_REGISTRY" {
  default = "docker.io"
}

variable "NODE_IMAGE" {
  default = "library/node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6"
}

variable "PYTHON_IMAGE" {
  default = "library/python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534"
}

variable "UV_IMAGE" {
  default = "ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85"
}

variable "GO_IMAGE" {
  default = "library/golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa"
}

variable "NPM_VERSION" {
  default = "11.21.3"
}

variable "AGENT_BROWSER_VERSION" {
  default = "0.31.1"
}

variable "PPTXGENJS_VERSION" {
  default = "4.0.1"
}

variable "SHARP_VERSION" {
  default = "0.35.5"
}

variable "LUCIDE_VERSION" {
  default = "1.24.0"
}

variable "TABLER_VERSION" {
  default = "3.44.0"
}

variable "GH_CLI_VERSION" {
  default = "2.102.0"
}

variable "IMAGE_VERSION" {
  default = "dev"
}

variable "REGISTRY_IMAGE" {
  default = "onyxdotapp/craft-runtime"
}

variable "TAG" {
  default = "dev"
}

group "default" {
  targets = ["runtime"]
}

target "runtime" {
  context    = "."
  dockerfile = "deployment/craft-runtime/Dockerfile"
  target     = "runtime"
  platforms  = ["linux/amd64"]
  tags       = ["${REGISTRY_IMAGE}:${TAG}"]

  args = {
    NODE_IMAGE            = "${BASE_IMAGE_REGISTRY}/${NODE_IMAGE}"
    PYTHON_IMAGE          = "${BASE_IMAGE_REGISTRY}/${PYTHON_IMAGE}"
    UV_IMAGE              = UV_IMAGE
    GO_IMAGE              = "${BASE_IMAGE_REGISTRY}/${GO_IMAGE}"
    NPM_VERSION           = NPM_VERSION
    AGENT_BROWSER_VERSION = AGENT_BROWSER_VERSION
    PPTXGENJS_VERSION      = PPTXGENJS_VERSION
    SHARP_VERSION         = SHARP_VERSION
    LUCIDE_VERSION        = LUCIDE_VERSION
    TABLER_VERSION        = TABLER_VERSION
    GH_CLI_VERSION        = GH_CLI_VERSION
    IMAGE_VERSION         = IMAGE_VERSION
  }
}

target "os" {
  inherits = ["runtime"]
  target   = "audit"
  tags     = ["onyx-sandbox-os:audit"]
}

target "container" {
  inherits = ["runtime"]
  target   = "container"
  tags     = ["${REGISTRY_IMAGE}:${TAG}-container"]
}

target "firecracker" {
  context    = "deployment/craft-fc"
  dockerfile = "Dockerfile.artifacts"
  target     = "artifacts"
  platforms  = ["linux/amd64"]
  args = {
    BASE_IMAGE_REGISTRY = BASE_IMAGE_REGISTRY
  }
}
