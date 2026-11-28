#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

# O uv.lock é a fonte única das versões das ferramentas do sandbox (com hashes).
uv export --frozen --only-group sandbox --no-emit-project \
	--project "$project_root" \
	--output-file "$project_root/docker/requirements-sandbox.txt"

docker build \
	--tag mat-sandbox:latest \
	--file "$project_root/docker/Dockerfile.sandbox" \
	"$project_root"
