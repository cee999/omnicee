#!/usr/bin/env bash
# One command, six checkpoints. Run before every release:  bash scripts/security_check.sh
# Exit code is non-zero if any checkpoint fails.
set -uo pipefail
cd "$(dirname "$0")/.."
FAIL=0
step() { printf '\n\033[1m== %s\033[0m\n' "$1"; }
ok()   { printf '   \033[32mPASS\033[0m %s\n' "$1"; }
bad()  { printf '   \033[31mFAIL\033[0m %s\n' "$1"; FAIL=1; }

step "1/6 Static analysis (bandit, medium severity and up)"
if bandit -r . -x ./tests,./webapp-react,./.venv,./backtest,./scripts -ll -q >/tmp/bandit.out 2>&1; then ok "no findings"; else cat /tmp/bandit.out | tail -25; bad "bandit findings"; fi

step "2/6 Python dependencies (pip-audit on the exact resolved versions)"
pip install --dry-run --ignore-installed -q -r requirements.txt --report /tmp/rep.json >/dev/null 2>&1 || true
python3 - <<'PY'
import json
r = json.load(open("/tmp/rep.json"))
open("/tmp/pins.txt", "w").write("\n".join(sorted(f"{i['metadata']['name']}=={i['metadata']['version']}" for i in r["install"])))
PY
if pip-audit -r /tmp/pins.txt --no-deps --disable-pip >/tmp/pipaudit.out 2>&1; then ok "no known vulnerabilities"; else tail -20 /tmp/pipaudit.out; bad "vulnerable Python packages"; fi

step "3/6 JavaScript dependencies (npm audit, all packages)"
if (cd webapp-react && npm audit >/tmp/npmaudit.out 2>&1); then ok "0 vulnerabilities"; else tail -15 /tmp/npmaudit.out; bad "vulnerable npm packages"; fi

step "4/6 Secrets in the code and the whole git history"
PAT='(ghp_|gho_|github_pat_)[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN (RSA |EC |OPENSSH |)PRIVATE KEY|xox[baprs]-[A-Za-z0-9-]{10,}|mongodb(\+srv)?://[^:[:space:]/<]+:[^@[:space:]<]{3,}@|sk-[A-Za-z0-9]{32,}|xkeysib-[A-Za-z0-9-]{30,}'
if git grep -nIE "$PAT" -- . ':!webapp-react/package-lock.json' ':!tests' | grep . ; then bad "secret-looking value in the tree"; else ok "tree is clean"; fi
if git log -p --all -G"$PAT" --format= -- . ':!node_modules/dotenv/README*' 2>/dev/null | grep -E '^\+' | grep -vE 'xkeysib-(test|x+)|<password>|user:pass@host|user:password@cluster\.mongodb\.net' | grep -E "$PAT" | grep . ; then bad "secret-looking value in history"; else ok "history is clean"; fi
if git ls-files | grep -E '(^|/)\.env$'; then bad ".env is tracked"; else ok "no .env file is tracked"; fi

step "5/6 Security regression tests (login, sessions, allow-list, policy, admin, bridge, fail-closed)"
if NODE_ENV=test python3 -m pytest -q tests/test_security_hardening.py tests/test_auth_policy.py tests/test_auth_e2e.py tests/test_ratelimit.py 2>&1 | tail -3 | grep -q passed; then ok "all pass"; else bad "security tests failed"; fi

step "6/6 Full test suites and lint"
if NODE_ENV=test python3 -m pytest -q tests >/tmp/py.out 2>&1 && ruff check . >/dev/null 2>&1; then ok "backend tests and lint"; else tail -8 /tmp/py.out; bad "backend tests or lint"; fi
if (cd webapp-react && npm test >/tmp/js.out 2>&1); then ok "frontend tests"; else tail -8 /tmp/js.out; bad "frontend tests"; fi

echo
if [ "$FAIL" -eq 0 ]; then printf '\033[32mAll checkpoints passed.\033[0m\n'; else printf '\033[31mOne or more checkpoints failed.\033[0m\n'; fi
exit "$FAIL"
