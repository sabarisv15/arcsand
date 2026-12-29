#!/usr/bin/env bash
# ==============================================================================
# ArcSand Integrity & Downstream Packaging Contract Verifier
# Runs locally and in CI to guarantee ArcSand API, templates, supply-chain pins,
# and the Windows/macOS installer contract consumed by ArcNave and Cyber-Arc stay intact.
#
# This script is static: it never needs Docker or network access. The behavioural
# guarantees (isolation, allowlists, readiness, installers) are proven by the test suite:
#   python3 -m unittest discover -s tests -p "test_*.py" -v
# ==============================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOTAL=10

fail() { echo "[FAIL] $*" >&2; exit 1; }
pass() { echo "[PASS] $*"; }

# 1. Required core & downstream installer contract files
for p in \
  LICENSE \
  NOTICE \
  THIRD-PARTY-LICENSES.md \
  pyproject.toml \
  requirements.lock \
  .python-version \
  .gitattributes \
  docker-compose.yml \
  docker-compose.offline.yml \
  Dockerfile.api \
  .env.example \
  templates/general/Dockerfile \
  templates/general/template.toml \
  templates/cyber/Dockerfile \
  templates/cyber/template.toml \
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

# 3. Python bytecode compilation checks (no __pycache__ left in the tree)
python3 - "$ROOT" <<'PY'
import pathlib, sys

root = pathlib.Path(sys.argv[1])
count = 0
for top in ("src", "sdk", "examples", "tests"):
    for path in sorted((root / top).rglob("*.py")):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
        count += 1
assert count >= 10, f"only {count} Python files found"
PY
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
except ModuleNotFoundError:
    print("       (PyYAML not installed: YAML structure checks skipped)")
else:
    for rel in ("docker-compose.yml", "docker-compose.offline.yml", ".github/workflows/ci.yml"):
        data = yaml.safe_load((root / rel).read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"Invalid YAML object in {rel}"
PY
pass "TOML manifests and YAML configs valid"

# 5. Zero stray build artifacts or secrets committed
for bad in .env dist build; do
  [[ ! -e "$ROOT/$bad" ]] || fail "Untracked/stray runtime artifact present: $bad"
done
if command -v git >/dev/null 2>&1 && git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  tracked_junk="$(git -C "$ROOT" ls-files | grep -E '(^|/)(__pycache__/|\.env$)|\.pyc$' || true)"
  [[ -z "$tracked_junk" ]] || fail "Runtime artifacts are tracked by git: $tracked_junk"
fi
pass "No stray runtime artifacts or secrets present"

# 6. Licensing: complete Apache-2.0 text plus NOTICE
python3 - "$ROOT" <<'PY'
import pathlib, sys

root = pathlib.Path(sys.argv[1])
text = (root / "LICENSE").read_text(encoding="utf-8")
required = [
    "Apache License",
    "Version 2.0, January 2004",
    "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION",
    "1. Definitions.",
    "2. Grant of Copyright License.",
    "3. Grant of Patent License.",
    "4. Redistribution.",
    "5. Submission of Contributions.",
    "6. Trademarks.",
    "7. Disclaimer of Warranty.",
    "8. Limitation of Liability.",
    "9. Accepting Warranty or Additional Liability.",
    "END OF TERMS AND CONDITIONS",
    "APPENDIX: How to apply the Apache License to your work.",
]
missing = [item for item in required if item not in text]
assert not missing, f"LICENSE is not the full Apache-2.0 text; missing: {missing}"
assert len(text.splitlines()) >= 200, "LICENSE is shorter than the full Apache-2.0 text"
assert "ArcSand" in (root / "NOTICE").read_text(encoding="utf-8"), "NOTICE does not name ArcSand"
PY
pass "LICENSE is the full Apache-2.0 text and NOTICE is present"

# 7. One Python version everywhere, dependencies pinned with hashes
python3 - "$ROOT" <<'PY'
import pathlib, re, sys, tomllib

root = pathlib.Path(sys.argv[1])
version = (root / ".python-version").read_text(encoding="utf-8").strip()
assert re.fullmatch(r"3\.\d+", version), f".python-version must be MAJOR.MINOR, got {version!r}"
major, minor = (int(x) for x in version.split("."))

project = tomllib.load((root / "pyproject.toml").open("rb"))["project"]
expected = f">={version},<{major}.{minor + 1}"
assert project["requires-python"] == expected, (
    f"pyproject requires-python is {project['requires-python']!r}, expected {expected!r}"
)

dockerfile = (root / "Dockerfile.api").read_text(encoding="utf-8")
froms = re.findall(r"^FROM\s+(\S+)", dockerfile, re.M)
assert froms == [f"python:{version}-slim"], f"Dockerfile.api base image is {froms}, expected python:{version}-slim"

ci = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
ci_versions = set(re.findall(r'python-version:\s*"?([0-9.]+)"?', ci))
assert ci_versions == {version}, f"ci.yml uses Python {sorted(ci_versions)}, expected only {version}"

lock = (root / "requirements.lock").read_text(encoding="utf-8")
pins = re.findall(r"^([A-Za-z0-9_.\-\[\]]+)==([^\s\\]+)", lock, re.M)
assert len(pins) >= 10, f"requirements.lock pins only {len(pins)} packages"
blocks = re.split(r"\n(?=[A-Za-z0-9_.\-\[\]]+==)", lock)
unhashed = [b.split("==")[0] for b in blocks if "==" in b.split("\n")[0] and "--hash=sha256:" not in b]
assert not unhashed, f"requirements.lock entries without hashes: {unhashed}"
locked = {name.lower().split("[")[0].replace("_", "-") for name, _ in pins}
for dep in project["dependencies"]:
    name = re.split(r"[\[<>=~! ]", dep, maxsplit=1)[0].lower().replace("_", "-")
    assert name in locked, f"{name} from pyproject.toml is not pinned in requirements.lock"
    assert re.search(r"(~=|==)", dep), f"pyproject dependency {dep!r} has no compatible-release or exact pin"

assert "--require-hashes -r requirements.lock" in dockerfile, "Dockerfile.api must install from requirements.lock with --require-hashes"
assert "--require-hashes -r requirements.lock" in ci, "ci.yml must install from requirements.lock with --require-hashes"
PY
pass "Python version is consistent and dependencies are hash-pinned"

# 8. Supply chain: no remote script piping, pinned downloads, pinned actions
python3 - "$ROOT" <<'PY'
import pathlib, re, sys

root = pathlib.Path(sys.argv[1])
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", "dist", "build", ".pytest_cache"}


def scanned(path: pathlib.Path) -> bool:
    parts = path.relative_to(root).parts
    if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in parts):
        return False  # generated or vendored, never shipped from this repository
    return path.suffix in {"", ".sh", ".command", ".ps1", ".bat", ".yml", ".yaml", ".toml"} and path.name != "verify-arcsand.sh"


scan = [p for p in root.rglob("*") if p.is_file() and scanned(p)]
pipe = re.compile(r"(curl|wget)[^\n|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b|\b(irm|iwr|Invoke-RestMethod|Invoke-WebRequest)\b[^\n|]*\|\s*(iex|Invoke-Expression)", re.I)
offenders = []
for path in scan:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        continue
    for lineno, line in enumerate(text.splitlines(), 1):
        if pipe.search(line):
            offenders.append(f"{path.relative_to(root)}:{lineno}")
assert not offenders, f"remote script piped into a shell: {offenders}"

pins = {}
for name in ("general", "cyber"):
    text = (root / "templates" / name / "Dockerfile").read_text(encoding="utf-8")
    args = dict(re.findall(r"^ARG\s+((?:OPENCODE|NODE)_(?:VERSION|SHA256_X64|SHA256_ARM64))=(\S+)", text, re.M))
    for key in ("OPENCODE_VERSION", "OPENCODE_SHA256_X64", "OPENCODE_SHA256_ARM64",
                "NODE_VERSION", "NODE_SHA256_X64", "NODE_SHA256_ARM64"):
        assert key in args, f"templates/{name}/Dockerfile does not pin {key}"
        if "SHA256" in key:
            assert re.fullmatch(r"[0-9a-f]{64}", args[key]), f"templates/{name}/Dockerfile {key} is not a SHA-256"
    assert text.count("sha256sum -c -") >= 2, f"templates/{name}/Dockerfile must verify Node.js and the harness archive"
    assert "opencode.ai" not in text, f"templates/{name}/Dockerfile still references the opencode.ai install script"
    pins[name] = args
assert pins["general"] == pins["cyber"], "general and cyber templates pin different versions or hashes"

for wf in sorted((root / ".github/workflows").glob("*.y*ml")):
    for lineno, line in enumerate(wf.read_text(encoding="utf-8").splitlines(), 1):
        m = re.match(r"\s*(?:-\s*)?uses:\s*(\S+)", line)
        if not m or m.group(1).startswith("./"):
            continue
        assert re.fullmatch(r"[\w.\-/]+@[0-9a-f]{40}", m.group(1)), (
            f"{wf.name}:{lineno}: action {m.group(1)!r} is not pinned to a full commit SHA"
        )
PY
pass "No remote scripts piped to a shell; harness, Node.js and GitHub Actions are pinned"

# 9. Deployment contract: Docker backend, optional .env, non-root image, renamed settings
python3 - "$ROOT" <<'PY'
import pathlib, re, sys

root = pathlib.Path(sys.argv[1])
try:
    import yaml
except ModuleNotFoundError:
    yaml = None

for rel in ("docker-compose.yml", "docker-compose.offline.yml"):
    text = (root / rel).read_text(encoding="utf-8")
    if yaml is not None:
        svc = yaml.safe_load(text)["services"]["arcsand-api"]
        env = svc["environment"]
        assert str(env.get("ARCSAND_BACKEND")) == "docker", f"{rel}: ARCSAND_BACKEND must be explicitly docker"
        assert svc.get("env_file") == [{"path": ".env", "required": False}], f"{rel}: env_file must be optional (.env, required: false)"
        assert "group_add" in svc, f"{rel}: group_add for the Docker socket group is missing"
        assert any("readyz" in str(part) for part in svc["healthcheck"]["test"]), f"{rel}: healthcheck must probe /readyz"
        assert not [k for k in env if k.startswith("CYBERARC_")], f"{rel}: CYBERARC_* settings must be ARCSAND_*"
        assert "ARCSAND_VLM_FALLBACK_KEY" not in env or "ARCSAND_FORWARD_VLM_KEY" in env, f"{rel}: VLM key forwarded without opt-in"
    else:
        assert re.search(r'ARCSAND_BACKEND:\s*"?docker"?', text), f"{rel}: ARCSAND_BACKEND must be explicitly docker"
        assert re.search(r"required:\s*false", text), f"{rel}: env_file must be optional"

env_example = (root / ".env.example").read_text(encoding="utf-8")
assert re.search(r"^ARCSAND_BACKEND=docker$", env_example, re.M), ".env.example must default to ARCSAND_BACKEND=docker"
assert re.search(r"^ARCSAND_ALLOWED_MOUNT_ROOTS=$", env_example, re.M), ".env.example must leave host mounts denied"
assert re.search(r"^ARCSAND_ALLOW_DEGRADED_BWRAP=0$", env_example, re.M), ".env.example must keep Bubblewrap fail-closed"
assert not re.search(r"^CYBERARC_", env_example, re.M), ".env.example still sets CYBERARC_* variables"

dockerfile = (root / "Dockerfile.api").read_text(encoding="utf-8")
users = re.findall(r"^USER\s+(\S+)", dockerfile, re.M)
assert users and users[-1].split(":")[0] not in {"root", "0"}, "Dockerfile.api must end with a non-root USER"

for rel in ("installers/install-windows.ps1", "installers/install-mac.command"):
    text = (root / rel).read_text(encoding="utf-8")
    for needle in ("ARCSAND_BACKEND", "/readyz", "arcsand-", "DOCKER_SOCKET_GID", "install-templates.txt"):
        assert needle in text, f"{rel} does not handle {needle}"

for name in ("general", "cyber"):
    text = (root / "templates" / name / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^WORKDIR\s+/workspace$", text, re.M), f"templates/{name}/Dockerfile must use WORKDIR /workspace"
    assert "VLM_FALLBACK_KEY" not in text, f"templates/{name}/Dockerfile bakes in a VLM key"
PY
pass "Compose, .env defaults, non-root API image and installers follow the deployment contract"

# 10. Line endings and Windows script hygiene
python3 - "$ROOT" <<'PY'
import pathlib, sys

root = pathlib.Path(sys.argv[1])
attrs = (root / ".gitattributes").read_text(encoding="utf-8")
for rule in ("*.bat text eol=crlf", "*.ps1 text eol=crlf", "*.sh text eol=lf", "*.command text eol=lf"):
    assert rule in attrs, f".gitattributes is missing: {rule}"

for path in sorted(list((root / "installers").glob("*.bat")) + list((root / "installers").glob("*.ps1"))):
    data = path.read_bytes()
    assert b"\n" not in data.replace(b"\r\n", b""), f"{path.name} must use CRLF line endings"
    try:
        data.decode("ascii")
    except UnicodeDecodeError as exc:
        raise AssertionError(f"{path.name} must be pure ASCII: {exc}") from None
for path in sorted(list((root / "scripts").glob("*.sh")) + list((root / "installers").glob("*.command"))):
    assert b"\r" not in path.read_bytes(), f"{path.relative_to(root)} must use LF line endings"
PY
PWSH_BIN="${ARCSAND_PWSH:-$(command -v pwsh || true)}"
if [[ -n "$PWSH_BIN" && -x "$PWSH_BIN" ]]; then
  for f in "$ROOT"/installers/*.ps1; do
    ARCSAND_PS1="$f" DOTNET_SYSTEM_GLOBALIZATION_INVARIANT="${DOTNET_SYSTEM_GLOBALIZATION_INVARIANT:-1}" \
      "$PWSH_BIN" -NoLogo -NoProfile -NonInteractive -Command '
        $tokens = $null; $errors = $null
        [void][System.Management.Automation.Language.Parser]::ParseFile($env:ARCSAND_PS1, [ref]$tokens, [ref]$errors)
        if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Host $_.ToString() }; exit 1 }
      ' || fail "PowerShell syntax error in $f"
  done
  pass "Line endings correct; PowerShell installers parse cleanly"
else
  pass "Line endings correct (pwsh not installed: PowerShell parse check skipped)"
fi

echo "=== ArcSand integrity check passed (${TOTAL}/${TOTAL}) ==="
