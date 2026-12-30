#!/usr/bin/env bash
set -euo pipefail

# Dual-Site SEO, GEO, Compliance & Anti-Duplication Runner (LinkChinaMed + Truexmed)
# Usage:
#   ./scripts/run-dual-site-audit.sh                       # uses HTTP_PROXY/HTTPS_PROXY if set
#   PROXY=http://127.0.0.1:7890 ./scripts/run-dual-site-audit.sh
#   MAX_PAGES=30 ./scripts/run-dual-site-audit.sh          # fast smoke run

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -f "$REPO_ROOT/.env.proxy" ]]; then
  # shellcheck disable=SC1091
  source "$REPO_ROOT/.env.proxy"
fi

PYTHON_BIN="${PYTHON_BIN:-$REPO_ROOT/.venv/bin/python}"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="python3"
fi

PROXY_ARGS=()
if [[ -n "${PROXY:-}" ]]; then
  PROXY_ARGS=(--proxy "$PROXY")
elif [[ -n "${HTTPS_PROXY:-}" ]]; then
  PROXY_ARGS=(--proxy "$HTTPS_PROXY")
fi

EXTRA_ARGS=()
if [[ -n "${MAX_PAGES:-}" && "${MAX_PAGES}" != "0" ]]; then
  EXTRA_ARGS+=(--max-pages "$MAX_PAGES")
fi
if [[ "${SKIP_ASSETS:-0}" == "1" ]]; then
  EXTRA_ARGS+=(--skip-assets)
fi

TS="$(date -u +%Y%m%d)"
mkdir -p logs reports

echo "[1/3] Auditing LinkChinaMed..."
"$PYTHON_BIN" -B auditor/full_site_audit.py \
  --profile sites/linkchinamed.json \
  "${PROXY_ARGS[@]}" "${EXTRA_ARGS[@]}" \
  "https://linkchinamed.com" "logs/linkchinamed-crawl.json"

"$PYTHON_BIN" -B auditor/generate_report.py \
  logs/linkchinamed-crawl.json \
  auditor/scoring_rules_v3.json \
  logs/linkchinamed-scored.json \
  "reports/linkchinamed-audit-${TS}.html" \
  "reports/linkchinamed-audit-${TS}.csv"

echo "[2/3] Auditing Truexmed..."
if "$PYTHON_BIN" -B auditor/full_site_audit.py \
  --profile sites/truexmed.json \
  "${PROXY_ARGS[@]}" "${EXTRA_ARGS[@]}" \
  "https://truexmed.com" "logs/truexmed-crawl.json"; then
  "$PYTHON_BIN" -B auditor/generate_report.py \
    logs/truexmed-crawl.json \
    auditor/scoring_rules_v3.json \
    logs/truexmed-scored.json \
    "reports/truexmed-audit-${TS}.html" \
    "reports/truexmed-audit-${TS}.csv"

  echo "[3/3] Running Cross-Site Anti-Duplication & Brand Isolation Guard..."
  "$PYTHON_BIN" -B auditor/cross_site_audit.py \
    logs/linkchinamed-crawl.json \
    logs/truexmed-crawl.json \
    --out-json "logs/cross-site-diff-${TS}.json" \
    --out-html "reports/cross-site-diff-${TS}.html"
  cp "logs/cross-site-diff-${TS}.json" "logs/cross-site-diff-latest.json"
else
  echo "[WARN] Truexmed crawl skipped/failed (check DNS or deployment status)."
fi

if [[ -f "$REPO_ROOT/.env.lark" ]]; then
  # shellcheck disable=SC1091
  source "$REPO_ROOT/.env.lark"
  "$PYTHON_BIN" -B scripts/lark_dual_site_notify.py \
    --lcm-scored logs/linkchinamed-scored.json \
    --tx-scored logs/truexmed-scored.json \
    --cross-diff logs/cross-site-diff-latest.json || echo "[WARN] Lark notification failed"
fi

echo "Done. Reports saved under $REPO_ROOT/reports/"
