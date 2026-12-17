#!/usr/bin/env bash
set -euo pipefail
dev=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
src=$(cd "${1:-$dev/.build/dynamo}" && pwd)
stage="$dev/.build/stage"
python_bin=${TFS_BUILD_PYTHON:-$(command -v python3)}
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$dev/.build/target}"
export CARGO_NET_OFFLINE=true
unset CARGO_ENCODED_RUSTFLAGS
export RUSTFLAGS='--cfg tokio_unstable -C target-cpu=generic'
export CARGO_PROFILE_DEV_OPT_LEVEL=2
export CARGO_PROFILE_DEV_DEBUG_ASSERTIONS=true
export CARGO_PROFILE_DEV_BUILD_OVERRIDE_OPT_LEVEL=0
export CARGO_BUILD_JOBS="${TFS_BUILD_JOBS:-8}"
export PYTHONPATH="$dev/runtime:$stage:$src/components/src:${PYTHONPATH:-}"
"$python_bin" "$src/components/src/dynamo/vllm/tests/test_kv_transfer_passthrough.py"
cd "$src/lib/bindings/python"
maturin build --offline --features tfs-admission --interpreter "$python_bin" --out "$dev/.build/wheels"
"$python_bin" - "$dev/.build" <<'PY'
from pathlib import Path
import sys
from zipfile import ZipFile

root = Path(sys.argv[1])
wheel, = (root / "wheels").glob("ai_dynamo_runtime-*.whl")
with ZipFile(wheel) as archive:
    archive.extractall(root / "stage")
PY
cd "$dev"
"$python_bin" - "$stage" <<'PY'
from pathlib import Path
import sys
import dynamo._core as core

loaded = Path(core.__file__).resolve()
assert loaded.is_relative_to(Path(sys.argv[1]).resolve()), loaded
assert b"DYN_TFS_STREAM_TIMEOUT_S" in loaded.read_bytes(), "missing stream timeout switch"
print("CORE=" + str(loaded))
PY
echo "DYN_STAGE=$stage"
echo "DYN_COMPONENTS=$src/components/src"
