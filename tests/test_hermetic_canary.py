"""
Hermeticity canary test (Package 2d).

Verifies that no environment variable visible during a test has the same
value (compared by SHA-256 hash only) as a variable defined in backend/.env
or backend/.env.staging, except values deliberately set by conftest/tests.
Never prints or stores secret values; reports variable NAMES only.
"""

import hashlib
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILES = (
    REPO_ROOT / "backend" / ".env",
    REPO_ROOT / "backend" / ".env.staging",
)
_CONFTEST_DUMMY_HASH = hashlib.sha256(
    b"test-not-real-dummy-credential-000000"
).hexdigest()


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _load_env_hashes(path: Path) -> dict[str, set[str]]:
    """Return {VAR_NAME: {sha256_of_value, ...}} without retaining plaintext values."""
    hashes: dict[str, set[str]] = {}
    if not path.exists():
        return hashes
    with path.open("r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            if not key or not val:
                continue
            hashes.setdefault(key, set()).add(_sha256(val))
    return hashes


def test_no_dotenv_values_leaked_into_os_environ():
    """Fail if any os.environ entry matches a value from backend/.env or .env.staging."""
    file_hashes: dict[str, set[str]] = {}
    for env_path in ENV_FILES:
        for k, hset in _load_env_hashes(env_path).items():
            file_hashes.setdefault(k, set()).update(hset)

    leaked_names = []
    for name, expected_hashes in sorted(file_hashes.items()):
        current = os.environ.get(name)
        if current is None:
            continue
        cur_hash = _sha256(current)
        if cur_hash == _CONFTEST_DUMMY_HASH:
            continue
        if cur_hash in expected_hashes:
            leaked_names.append(name)

    assert not leaked_names, (
        "Environment variables still match backend/.env or backend/.env.staging: "
        + ", ".join(leaked_names)
    )
