#!/usr/bin/env bash
# check            run the two browser suites CI runs, in parallel, on the working tree
# accept ID [ID]   copy reviewed screenshots from the last check into baselines/
set -euo pipefail
export PATH="/root/.local/bin:${PATH}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VENV="/root/jsa-visual-venv"
RUN="/root/jsa-visual-run"
PY="${VENV}/bin/python"
ART="tests/visual/artifacts"
SHARDS="${SHARDS:-4}"

if [[ "${1:-check}" == "accept" ]]; then
  shift
  [[ $# -gt 0 ]] || { echo "accept needs at least one screenshot id, such as home__phone"; exit 2; }
  for id in "$@"; do
    cp "${REPO}/${ART}/${id}.png" "${REPO}/tests/visual/baselines/${id}.png"
  done
  exit 0
fi
[[ "${1:-check}" == "check" ]] || { echo "usage: $0 [check | accept ID...]"; exit 2; }

# The Windows drive is slow from WSL and parallel runs would share caches, so test a Linux copy.
rm -rf "${RUN}" "${REPO:?}/${ART}"
mkdir -p "${RUN}/logs" "${REPO}/${ART}"
cd "${REPO}"
git -c safe.directory='*' ls-files -z --cached --others --exclude-standard \
  | tar --null --ignore-failed-read -cf - -T - 2>/dev/null | tar -xf - -C "${RUN}"
cd "${RUN}"
[[ -x "${PY}" ]] || uv venv -q --python 3.11 "${VENV}"
uv pip install -q --python "${PY}" -r requirements-test.txt
"${PY}" -m playwright install chromium >/dev/null

export APP_OFFLINE=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Do not export LOCALAPPDATA so Linux Playwright cannot pick a Windows Chrome.
unset LOCALAPPDATA || true
"${PY}" -m pytest --collect-only -q -p no:cacheprovider \
  tests/test_responsive_layout.py tests/test_visual_regression.py | grep '::' > logs/ids
split -n "r/${SHARDS}" -d -a 2 logs/ids logs/part.
pids=()
for part in logs/part.*; do
  mapfile -t ids < "${part}"
  "${PY}" -m pytest -q -rs -p no:cacheprovider --tb=line "${ids[@]}" > "logs/out.${part##*.}" 2>&1 &
  pids+=("$!")
done
status=0
for pid in "${pids[@]}"; do wait "${pid}" || status=1; done
echo "$(wc -l < logs/ids) cases"
grep -ahE '^E  .*(Failed|Error)|^SKIPPED|(passed|failed|error).* in ' logs/out.* || true
if grep -qaE '^SKIPPED|[0-9]+ skipped' logs/out.*; then echo "skipped cases fail CI"; status=1; fi
if [[ -d "${ART}" ]]; then cp -r "${ART}/." "${REPO}/${ART}/"; fi
exit "${status}"
