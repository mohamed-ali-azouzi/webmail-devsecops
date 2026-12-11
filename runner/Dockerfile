# Self-hosted GitHub Actions runner for the DevSecOps pipeline, with the scanners the workflow calls.
FROM myoung34/github-runner:latest
RUN apt-get update && apt-get install -y --no-install-recommends jq curl python3-pip pipx && rm -rf /var/lib/apt/lists/* \
 && curl -sfL https://raw.githubusercontent.com/aquasecurity/trivy/main/contrib/install.sh | sh -s -- -b /usr/local/bin \
 && GL=$(curl -s https://api.github.com/repos/gitleaks/gitleaks/releases/latest | jq -r .tag_name | tr -d v) \
 && curl -sfL "https://github.com/gitleaks/gitleaks/releases/download/v${GL}/gitleaks_${GL}_linux_x64.tar.gz" | tar -xz -C /usr/local/bin gitleaks \
 && PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install semgrep \
 && gitleaks version && trivy --version | head -1 && semgrep --version && jq --version && docker compose version
