#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec conda run --no-capture-output -n gen_conda python -m scripts.run_web "$@"
