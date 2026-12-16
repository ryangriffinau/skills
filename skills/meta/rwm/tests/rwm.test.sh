#!/usr/bin/env bash
# Run the rwm unit tests. They need Python 3.9 or later and nothing else.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
PYTHONDONTWRITEBYTECODE=1 "${PYTHON:-python3}" -m unittest -q test_rwm.py
echo "ok - rwm unit tests"
