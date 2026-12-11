# Build and start the self-hosted GitHub Actions runner as a Docker container on this PC.
# Usage:  powershell -ExecutionPolicy Bypass -File .\start-runner.ps1        (needs: Docker Desktop running, gh logged in)
# Stop:   docker stop gh-runner      Remove for good: docker rm -f gh-runner; docker volume rm gh-runner-data
$ErrorActionPreference = 'Stop'
$repo = 'mohamed-ali-azouzi/webmail-devsecops'
docker build -t devsecops-runner $PSScriptRoot
if ($LASTEXITCODE -ne 0) { throw 'runner image build failed' }
docker rm -f gh-runner 2>$null | Out-Null
$token = gh api -X POST "repos/$repo/actions/runners/registration-token" --jq .token
# --network host: the workflow reaches the lab on 127.0.0.1 (8080, 9091) like a runner installed on the machine.
# /tmp/runner is mounted at the same path so "docker run -v $PWD/..." in the jobs points at the checkout.
docker run -d --name gh-runner --restart unless-stopped --network host `
  -e REPO_URL="https://github.com/$repo" -e RUNNER_TOKEN=$token -e RUNNER_NAME=lab-pc -e RUNNER_SCOPE=repo `
  -e RUNNER_WORKDIR=/tmp/runner/work -e CONFIGURED_ACTIONS_RUNNER_FILES_DIR=/runner/data -e DISABLE_AUTO_UPDATE=true -e RUN_AS_ROOT=true -e DISABLE_AUTOMATIC_DEREGISTRATION=true -e DEBUG_OUTPUT=true `
  -v /var/run/docker.sock:/var/run/docker.sock -v /tmp/runner:/tmp/runner -v gh-runner-data:/runner/data `
  devsecops-runner | Out-Null
Start-Sleep 15
gh api "repos/$repo/actions/runners" --jq .runners[].status
