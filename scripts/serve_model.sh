#!/usr/bin/env bash
# Model server only. Does not install anything, load BGE, or create Python environments.
set -euo pipefail
cd "$(dirname "$0")/.."
MODEL_RUNTIME="$PWD/_mac_runtime"
MODEL_BINARY="$MODEL_RUNTIME/ollama/ollama"
if [ ! -x "$MODEL_BINARY" ]; then
  MODEL_BINARY="$(command -v ollama || true)"
fi
if [ -z "$MODEL_BINARY" ] || [ ! -x "$MODEL_BINARY" ]; then
  echo 'Ollama가 없습니다. 실행 안내의 모델 준비 명령(--download-ollama)을 먼저 실행하세요.' >&2
  exit 1
fi
export OLLAMA_MODELS="$MODEL_RUNTIME/models" OLLAMA_HOST=127.0.0.1:11435
export OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_KEEP_ALIVE=10m OLLAMA_NO_CLOUD=1
exec "$MODEL_BINARY" serve
