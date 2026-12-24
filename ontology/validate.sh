#!/usr/bin/env bash
set -u
cd "$(dirname "$0")"

dl_folder=$(mktemp -d) || exit 1
trap 'rm -rf -- "$dl_folder"' EXIT

failures=0
checks=0

expect() {
  local label="$1" want_status="$2" must_contain="$3"
  shift 3
  local output status
  output=$("$@" 2>&1)
  status=$?
  checks=$((checks + 1))
  printf '%s\n' "$output" | grep -E '^(SHACL|closure drift|  informational|TBox lint|TBox guard|DL controls|FAIL|  FAIL)' | sed 's/^/  /'
  if [ "$status" -eq "$want_status" ] && printf '%s\n' "$output" | grep -q -- "$must_contain"; then
    echo "PASS (exit $status as expected): $label"
  else
    echo "UNEXPECTED (exit $status, wanted $want_status and '$must_contain'): $label"
    printf '%s\n' "$output" | tail -n 25
    failures=$((failures + 1))
  fi
}

informational() {
  local label="$1"
  shift
  echo "INFO (not a gate): $label"
  "$@" 2>&1 | grep -E '^reasonable' | sed 's/^/  /'
}

export UV_EXCLUDE_NEWER=2026-12-21T00:00:00Z
shacl_cmd=(uv run --quiet --no-project --with rdflib==7.6.0 --with pyshacl==0.40.1 python shacl_gate.py)
drift_cmd=(uv run --quiet --no-project --with rdflib==7.6.0 python closure_drift.py)
py_cmd=(uv run --quiet --no-project --with rdflib==7.6.0 --with reasonable==0.4.4 --with owlready2==0.51 python check.py)
lint_cmd=(uv run --quiet --no-project --with rdflib==7.6.0 python tbox_lint.py)
guard_cmd=(uv run --quiet --no-project --with rdflib==7.6.0 python tbox_guard.py)
tbox=(memory.ttl development.ttl)
expected_dl_controls=102

echo "== SHACL, no inference, TBox merged into the data graph (decisions 7, 54)"
expect "SHACL on the TBox alone" 0 "conforms True" "${shacl_cmd[@]}" tbox
expect "SHACL on TBox + example" 0 "conforms True" "${shacl_cmd[@]}" example
expect "SHACL on TBox + example + shacl-invalid: every bad node flagged for the reason in expected-violations.tsv, no example node flagged" 0 "flagged for the expected reason" "${shacl_cmd[@]}" negative
expect "SHACL rules (rules.ttl, read path only): every example assertion's derived channel equals its stated one; a wrong stated channel differs" 0 "caught True" "${shacl_cmd[@]}" rules

echo "== Closed-shape drift check (decision 49)"
expect "closure lists equal the paths declared for each record kind" 0 "0 drifts" "${drift_cmd[@]}"

echo "== OWL RL closure with reasonable (informational: reasonable lacks cax-adc, so disjointness is not detected)"
informational "reasonable on TBox + example" "${py_cmd[@]}" reasonable "${tbox[@]}" fixtures/example.ttl

echo "== TBox lint from the decisions (absent terms, scheme members, trust pairs), each rule with a negative control"
expect "TBox lint" 0 "0 failures" "${lint_cmd[@]}"

echo "== TBox guard for the MVP write profile (MVP implementation decision 1): memory.ttl only, each rule with negative controls"
expect "TBox guard" 0 "; 0 failures" "${guard_cmd[@]}"

echo "== HermiT OWL 2 DL consistency"
expect "HermiT on the TBox alone" 0 "HermiT: consistent" "${py_cmd[@]}" hermit "${tbox[@]}"
expect "HermiT on TBox + example" 0 "HermiT: consistent" "${py_cmd[@]}" hermit "${tbox[@]}" fixtures/example.ttl
expect "DL controls generated from decision-axioms.tsv" 0 "^DL controls: [1-9]" python3 -I make_dl_fixtures.py "$dl_folder"
dl_controls=0
while IFS=$'\t' read -r fixture outcome source locator; do
  dl_controls=$((dl_controls + 1))
  if [ "$outcome" = "inconsistent" ]; then
    expect "HermiT control $source ($locator) $(basename "$fixture" .ttl): inconsistent" 2 "HermiT: INCONSISTENT" "${py_cmd[@]}" hermit "${tbox[@]}" "$fixture"
  else
    expect "HermiT control $source ($locator) $(basename "$fixture" .ttl): consistent" 0 "HermiT: consistent" "${py_cmd[@]}" hermit "${tbox[@]}" "$fixture"
  fi
done < "$dl_folder/controls.tsv"
if [ "$dl_controls" -ne "$expected_dl_controls" ]; then
  echo "UNEXPECTED: $dl_controls DL controls listed, wanted $expected_dl_controls"
  failures=$((failures + 1))
fi

echo "== Checks that need data outside the prototype graph (listed, not run; out-of-graph-checks.tsv)"
tail -n +2 out-of-graph-checks.tsv | while IFS=$'\t' read -r catalogue locator check why where; do
  echo "  NOT RUN $catalogue ($locator): $check -- $where"
done

echo "checks: $checks (DL controls: $dl_controls); unexpected outcomes: $failures"
[ "$failures" -eq 0 ]
