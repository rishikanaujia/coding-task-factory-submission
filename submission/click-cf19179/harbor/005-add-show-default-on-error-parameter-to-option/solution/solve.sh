#!/bin/bash
# The reference solution: the validated patch, applied as it is.
set -euo pipefail
cd /app
git apply --verbose "$(dirname "$0")/patch.diff"
