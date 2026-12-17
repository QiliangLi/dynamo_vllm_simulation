#!/usr/bin/env bash
set -euo pipefail
pkg=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
src="${1:-$pkg/../.build/dynamo}"
rev=30b7c5c38a5fa0fb2acecd66086de7963eee0e35
if [[ ! -d "$src" ]]; then
    git clone --depth 1 --branch v1.2.0 https://github.com/ai-dynamo/dynamo.git "$src"
fi
cd "$src"
[[ $(git rev-parse HEAD) == "$rev" && -z $(git rev-parse --show-prefix) ]] || {
    echo "Expected the Dynamo 1.2.0 checkout at $rev" >&2
    exit 1
}
git apply --check "$pkg/a2.patch"
git apply "$pkg/a2.patch"
cp -R "$pkg/overlay/." .
echo "DYNAMO_SOURCE=$PWD"
