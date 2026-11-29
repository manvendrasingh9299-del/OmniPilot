#!/usr/bin/env bash
# One-command setup + check for the Autonomous Computer Operator.
#   ./scripts/quickstart.sh
# Optional environment variables:
#   SKIP_INSTALL=1   use the current Python as-is (no venv, no pip install)
#   SKIP_TESTS=1     skip the ~35 s unit-test run
set -euo pipefail
cd "$(dirname "$0")/.."

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

PY=python3
for candidate in python3.13 python3.12 python3.11; do
  command -v "$candidate" >/dev/null 2>&1 && { PY="$candidate"; break; }
done
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || die "Python 3.11+ is required (found: $("$PY" --version 2>&1)). macOS: brew install python@3.12"

if [ "${SKIP_INSTALL:-0}" != "1" ]; then
  if [ "$(uname)" = "Darwin" ] && ! command -v tesseract >/dev/null 2>&1; then
    die "Tesseract (the OCR engine) is not installed. Run: brew install tesseract   then re-run this script."
  fi
  say "Creating virtual environment (.venv) and installing dependencies"
  [ -d .venv ] || "$PY" -m venv .venv
  PY=.venv/bin/python
  "$PY" -m pip install --quiet --upgrade pip
  "$PY" -m pip install --quiet -r requirements.txt
fi

if [ "${SKIP_TESTS:-0}" != "1" ]; then
  say "1/3  Unit tests (no display needed)"
  "$PY" -m unittest discover -s tests -t . 2>&1 | tail -4
fi

say "2/3  Environment check (doctor)"
"$PY" main.py doctor || printf '\n(doctor reported problems: fix the FAIL lines above, usually macOS permissions)\n'

say "3/3  Dry run on the mock desktop (touches nothing on your machine)"
"$PY" main.py --backend mock run examples/01_mouse_and_screenshot.json

cat <<MSG

All automated checks done. Now try it on your REAL screen, in this order:

  source .venv/bin/activate        # if you used the venv
  python main.py screenshot --out shot.png          # open shot.png: must show your real desktop
  python main.py run examples/01_mouse_and_screenshot.json   # pointer traces a square
  python main.py analyze --annotate seen.png        # open seen.png: do the boxes sit on real controls?
  python main.py find "Help" --annotate found.png   # with any app open

Full checklist: README.md -> "Verify on your Mac". Stop a running task any time with Ctrl+C,
or 'python main.py stop' in a second terminal.
MSG
