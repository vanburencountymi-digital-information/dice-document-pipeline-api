#!/usr/bin/env bash
# Runs the quality checks from the README in small batches, each with a freshly started
# OCR server, so a low-memory machine does not run out. It only compares; it never
# re-records the saved results.
#
# usage: scripts/check-quality.sh slices|fixtures <label>
#   slices    the county packet slices (like `make check-pdf-quality`)
#   fixtures  every test PDF (like `make check-ocr-regression`)
#   JAR=/path/to.jar  tries another OCR jar without rebuilding the image
#   RUNS_DIR=/path    where results go (default ~/dice-quality-runs)
set -euo pipefail
# A relative JAR= means relative to where you are, not to the repository.
JAR=${JAR:+$(realpath -m "$JAR")}
cd "$(dirname "$0")/.."

usage="usage: $0 slices|fixtures <label>"
mode=${1:?$usage}
label=${2:?$usage}
# The label becomes part of a Docker mount, which a colon or slash would break.
[[ $label =~ ^[A-Za-z0-9._-]+$ ]] || { echo "use only letters, numbers, . _ - in the label" >&2; exit 2; }
FIXTURES=remediation/tests/fixtures
JAR_TARGET=/usr/local/lib/python3.12/site-packages/opendataloader_pdf/jar/opendataloader-pdf-cli.jar
# Docker only mounts absolute paths.
out=$(realpath -m "${RUNS_DIR:-$HOME/dice-quality-runs}/$label/$mode")

case $mode in
  slices | fixtures) ;;
  *) echo "$usage" >&2; exit 2 ;;
esac
# Run as you, so the results are yours. That user has no home folder in the image.
compose_run=(docker compose run --rm -T --user "$(id -u):$(id -g)" -e HOME=/tmp)
if [ -n "${JAR:-}" ]; then
  [ -f "$JAR" ] || { echo "no jar at $JAR" >&2; exit 2; }
  # If the image moved the jar, the mount would be ignored and the old jar tested.
  "${compose_run[@]}" --no-deps app test -f "$JAR_TARGET" \
    || { echo "the image has no jar at $JAR_TARGET" >&2; exit 2; }
  compose_run+=(-v "$JAR:$JAR_TARGET:ro")
fi

# Every run restarts the one OCR server, so only one run can go at a time.
exec 9>/tmp/dice-check-quality.lock
flock -n 9 || { echo "another quality run is in progress" >&2; exit 2; }
# Old results would be counted with the new ones.
mkdir -p "$(dirname "$out")"
mkdir "$out" || { echo "pick a new label" >&2; exit 2; }

fresh_ocr_server() {
  docker compose up -d --force-recreate opendataloader-hybrid
  for _ in $(seq 60); do
    curl -sf --max-time 5 localhost:5002/health >/dev/null && return
    sleep 5
  done
  echo "the OCR server did not become healthy" >&2
  exit 1
}

# The batches are small because the OCR server runs out of memory after about 25 documents.
if [ "$mode" = slices ]; then
  files=("$FIXTURES"/edge-cases/boc1020-*.pdf)
  for ((i = 0; i < ${#files[@]}; i += 3)); do
    fresh_ocr_server
    echo "=== batch from file $((i + 1)) of ${#files[@]}"
    "${compose_run[@]}" -v "$out:/out" app python manage.py pdf_quality_report "${files[@]:i:3}" \
      --run-pipeline --truth-dir "$FIXTURES/ocr_truth" --output-dir /out
  done
  "${compose_run[@]}" -v "$PWD/$FIXTURES/quality_baseline:/base:ro" -v "$out:/out:ro" app \
    python manage.py pdf_quality_compare /base /out --fail-on-regression >"$out/compare.txt" 2>&1 \
    || { echo "something got worse or could not be compared, see $out/compare.txt" >&2; exit 1; }
  echo "nothing got worse: $out/compare.txt"
else
  mapfile -t files < <(cd "$FIXTURES" && ls original/*.pdf edge-cases/*.pdf)
  [ "${#files[@]}" -gt 0 ] || { echo "no test PDFs found" >&2; exit 1; }
  mkdir -p "$out/diff"
  failed=0
  for ((i = 0; i < ${#files[@]}; i += 4)); do
    # check_ocr_regression takes no file names, so give it folders holding only this batch.
    subset=$out/subset-$i
    mkdir -p "$subset/original" "$subset/edge-cases"
    for file in "${files[@]:i:4}"; do cp "$FIXTURES/$file" "$subset/$file"; done
    fresh_ocr_server
    echo "=== batch from file $((i + 1)) of ${#files[@]}"
    # Carry on after a failed batch, so one run shows every difference.
    "${compose_run[@]}" \
      -v "$subset/original:/app/$FIXTURES/original:ro" \
      -v "$subset/edge-cases:/app/$FIXTURES/edge-cases:ro" \
      -v "$PWD/$FIXTURES/ocr_regression_baseline:/app/$FIXTURES/ocr_regression_baseline:ro" \
      -v "$out/diff:/app/remediation/tests/diff_history" \
      app python manage.py check_ocr_regression || failed=$((failed + 1))
    rm -r "$subset"
  done
  [ "$failed" = 0 ] || { echo "$failed batches failed; diffs in $out/diff" >&2; exit 1; }
  # check_ocr_regression exits 0 when output differs; its HTML reports are the only sign.
  changed=$(find "$out/diff" -name '*.html' | wc -l)
  [ "$changed" = 0 ] || { echo "$changed test PDFs differ; see $out/diff" >&2; exit 1; }
  echo "all ${#files[@]} test PDFs match"
fi
