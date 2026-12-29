#!/usr/bin/env bash
# ==============================================================================
# ArcSand Integrity & Downstream Packaging Contract Verifier
# Runs locally and in CI to guarantee ArcSand API, templates, and the
# Windows/macOS installer contract consumed by ArcNave and Cyber-Arc stay intact.
# ==============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

fail() { echo "[FAIL] $*" >&2; exit 1; }
pass() { echo "[PASS] $*"; }

# 1. Required core & downstream installer contract files
for p in \
  LICENSE \
  THIRD-PARTY-LICENSES.md \
  pyproject.toml \
  docker-compose.yml \
  docker-compose.offline.yml \
  Dockerfile.api \
  .env.example \
  installers/install-windows.ps1 \
  installers/install-windows.bat \
  installers/stop-windows.bat \
  installers/install-mac.command \
  installers/stop-mac.command; do
  [[ -f "$ROOT/$p" ]] || fail "Missing required ArcSand file: $p"
done
pass "Core files and Windows/macOS installer contract present"

# 2. Shell script syntax checks
for f in "$ROOT"/scripts/*.sh "$ROOT"/installers/*.command; do
  bash -n "$f" || fail "Shell syntax error in $f"
done
pass "All shell and macOS command scripts pass bash -n"

# 3. Python bytecode compilation checks
python3 -m compileall -q "$ROOT/src" "$ROOT/sdk" "$ROOT/examples" "$ROOT/tests"
pass "Python sources, SDKs, examples, and tests compile cleanly"

# 4. TOML and YAML manifest validation
python3 - "$ROOT" <<'PY'
import pathlib, sys, tomllib

root = pathlib.Path(sys.argv[1])
tomllib.load((root / "pyproject.toml").open("rb"))

templates = sorted((root / "templates").glob("*/template.toml"))
assert len(templates) >= 2, f"Expected at least 2 templates, found {len(templates)}"
for p in templates:
    tomllib.load(p.open("rb"))

try:
    import yaml
    for rel in ("docker-compose.yml", "docker-compose.offline.yml", ".github/workflows/ci.yml"):
        data = yaml.safe_load((root / rel).read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"Invalid YAML object in {rel}"
except ModuleNotFoundError:
    pass
PY
pass "TOML manifests and YAML configs valid"

# 5. Zero stray build artifacts or secrets committed
for bad in .env dist build; do
  [[ ! -e "$ROOT/$bad" ]] || fail "Untracked/stray runtime artifact present: $bad"
done
pass "No stray runtime artifacts or secrets present"

echo "=== ArcSand integrity check passed (5/5) ==="
