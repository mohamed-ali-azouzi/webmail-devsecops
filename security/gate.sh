#!/usr/bin/env bash
# Usage: gate.sh <scanner> <critical> <high> <medium> <low>
# Policy: Critical/High -> BLOCK (exit 1), Medium -> WARN, Low -> REPORT.
set -euo pipefail
scanner=$1 c=$2 h=$3 m=$4 l=$5

blocked=0
[ $((c + h)) -gt 0 ] && blocked=1
if [ "$blocked" = 1 ]; then decision=BLOCK; elif [ "$m" -gt 0 ]; then decision=WARN; else decision=PASS; fi

# Push the results to Prometheus (via Pushgateway) for the security dashboard and alerting.
cat <<EOF | curl -sf --data-binary @- "${PUSHGATEWAY_URL:-http://127.0.0.1:9091}/metrics/job/devsecops/scanner/${scanner}" \
  || echo "::warning::Pushgateway unreachable, results not published"
# TYPE security_findings gauge
security_findings{severity="critical"} $c
security_findings{severity="high"} $h
security_findings{severity="medium"} $m
security_findings{severity="low"} $l
# TYPE security_gate_blocked gauge
security_gate_blocked $blocked
# TYPE security_scan_timestamp_seconds gauge
security_scan_timestamp_seconds $(date +%s)
EOF

# Human-readable report in the GitHub run summary.
{
  echo "### Security gate: ${scanner}"
  echo "| Critical | High | Medium | Low | Decision |"
  echo "|---|---|---|---|---|"
  echo "| $c | $h | $m | $l | **$decision** |"
} >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"

[ "$decision" = WARN ] && echo "::warning::${scanner}: $m medium finding(s) allowed by policy, triage required"
[ "$decision" = BLOCK ] && echo "::error::${scanner}: $((c + h)) critical/high finding(s), pipeline BLOCKED by policy"
exit $blocked
