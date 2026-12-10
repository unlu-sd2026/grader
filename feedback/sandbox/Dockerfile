# Test runner image for the feedback agent sandbox.
# Contains only what the hidden tests need. No credentials are ever baked in or passed.
FROM python:3.13-slim

ARG TARGETARCH
ARG KUBECONFORM_VERSION=v0.6.7
ARG HADOLINT_VERSION=v2.12.0
ARG TERRAFORM_VERSION=1.9.8

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl unzip ca-certificates \
 && ARCH="${TARGETARCH:-amd64}" \
 && curl -fsSL "https://github.com/yannh/kubeconform/releases/download/${KUBECONFORM_VERSION}/kubeconform-linux-${ARCH}.tar.gz" \
      | tar xz -C /usr/local/bin kubeconform \
 && HARCH=$([ "$ARCH" = "arm64" ] && echo arm64 || echo x86_64) \
 && curl -fsSL -o /usr/local/bin/hadolint "https://github.com/hadolint/hadolint/releases/download/${HADOLINT_VERSION}/hadolint-Linux-${HARCH}" \
 && chmod +x /usr/local/bin/hadolint \
 && curl -fsSL -o /tmp/tf.zip "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_${ARCH}.zip" \
 && unzip -q /tmp/tf.zip -d /usr/local/bin && rm /tmp/tf.zip \
 && apt-get purge -y curl unzip && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

# The sandbox has no network, but kubeconform downloads JSON schemas by default. Bake the
# schemas for the kinds used in the course (same "master-standalone" set the grader uses online)
# and wrap the binary so it reads them locally. Kinds not listed here still try the network and
# are reported as sandbox (infra) failures, never blamed on the student.
ARG K8S_SCHEMAS="service-v1 deployment-apps-v1 configmap-v1 secret-v1 statefulset-apps-v1 \
  persistentvolumeclaim-v1 persistentvolume-v1 namespace-v1 ingress-networking-v1 \
  horizontalpodautoscaler-autoscaling-v2 horizontalpodautoscaler-autoscaling-v1 job-batch-v1 \
  cronjob-batch-v1 daemonset-apps-v1 replicaset-apps-v1 pod-v1 serviceaccount-v1 \
  networkpolicy-networking-v1 poddisruptionbudget-policy-v1 role-rbac-v1 rolebinding-rbac-v1 \
  clusterrole-rbac-v1 clusterrolebinding-rbac-v1"
RUN python - <<'EOF'
import os, urllib.request
base = "https://raw.githubusercontent.com/yannh/kubernetes-json-schema/master/master-standalone/"
dest = "/opt/k8s-schemas/master-standalone"
os.makedirs(dest, exist_ok=True)
for name in os.environ["K8S_SCHEMAS"].split():
    urllib.request.urlretrieve(f"{base}{name}.json", f"{dest}/{name}.json")
EOF
RUN mv /usr/local/bin/kubeconform /usr/local/bin/kubeconform-real \
 && printf '%s\n' '#!/bin/sh' \
    'exec /usr/local/bin/kubeconform-real -schema-location "/opt/k8s-schemas/master-standalone/{{ .ResourceKind }}{{ .KindSuffix }}.json" -schema-location default "$@"' \
    > /usr/local/bin/kubeconform \
 && chmod +x /usr/local/bin/kubeconform

# Docker CLI + compose plugin: in compose mode the hidden tests call `docker compose` and
# `docker build`. They talk to a per-submission docker:dind daemon (DOCKER_HOST), never to the host.
ARG DOCKER_CLI_VERSION=27.5.1
ARG COMPOSE_VERSION=v2.32.4
RUN python - <<'EOF'
import io, os, tarfile, urllib.request
arch = {"amd64": "x86_64", "arm64": "aarch64"}[os.environ.get("TARGETARCH") or "amd64"]
v = os.environ["DOCKER_CLI_VERSION"]
data = urllib.request.urlopen(f"https://download.docker.com/linux/static/stable/{arch}/docker-{v}.tgz").read()
with tarfile.open(fileobj=io.BytesIO(data)) as t:
    member = t.getmember("docker/docker")
    member.name = "docker"
    t.extract(member, "/usr/local/bin")
os.makedirs("/usr/local/lib/docker/cli-plugins", exist_ok=True)
dst = "/usr/local/lib/docker/cli-plugins/docker-compose"
urllib.request.urlretrieve(
    f"https://github.com/docker/compose/releases/download/{os.environ['COMPOSE_VERSION']}/docker-compose-linux-{arch}", dst
)
os.chmod(dst, 0o755)
EOF

RUN pip install --no-cache-dir pytest==8.3.4 pyyaml==6.0.2 requests==2.32.3

USER 65534:65534
WORKDIR /work
