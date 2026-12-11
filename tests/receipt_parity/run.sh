#!/bin/sh
# Compares the JS and Python EBM receipt builders. Needs node + python3, not Odoo.
set -e
D=$(cd "$(dirname "$0")" && pwd); M=$D/../..; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
python3 -I "$D/cases.py" > "$T/cases.json"
"${NODE:-node}" "$D/build.mjs" "$M/static/src/js/ebm_receipt_data.js" < "$T/cases.json" > "$T/js.json"
python3 -I "$D/compare.py" "$M/models/ebm_receipt_data.py" "$T/cases.json" "$T/js.json"
