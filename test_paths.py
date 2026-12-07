"""All throwaway test files live under ~/Documents/TEST/<topic>/."""

from __future__ import annotations

import atexit
import hashlib
import os
import re
import shutil
import tempfile
import traceback
from pathlib import Path

TEST_TOPICS = (
    "estimator",
    "takeoff",
    "gnucash",
    "qwen-books",
    "job-books",
    "ebay-local",
    "other",
)


# (8:52 PM card): TEST is a whole first word or prefix token, any case: "TEST", "TEST Smoke",
# "test 123", "TEST-7589e62", "Sample_100-Example-St", "TEST: faucet". A longer word that only starts with the letters is a
# real name: "Testa Rossi", "Testerson", "TESTING Co".
_TEST_TOKEN = re.compile(r"\Atest(?=\Z|[\s\-_:.,;/#()\[\]])", re.I)


def is_test_word(text: object) -> bool:
    """True when ``text`` starts with TEST as a whole word or prefix token."""
    return _TEST_TOKEN.match(" ".join(str(text or "").split())) is not None


def is_test_label(*parts: object) -> bool:
    for raw in parts:
        if is_test_word(raw):
            return True
    return False


def job_is_test(*parts: object) -> bool:
    """True when a job key, last name, customer name, or work folder starts with TEST.

 "Sample Customer" is a TEST job. A smoke job whose key, name,
 and work folder do not start with TEST stays a real job, so deposit and
 Log payment stay available. The same startswith rule as is_test_label.
 The phone badge reads the is_test field this feeds. It does not scan the
 display name on its own.
 """
    return is_test_label(*parts)


class TestRootRefused(RuntimeError):
    """A delete or overwrite aimed at the real ~/Documents/TEST tree (or a topic folder in it)."""


_PRIVATE_TEST_ROOT: Path | None = None


def _under_test_runner() -> bool:
    """True when a unittest or pytest frame is on the stack (any runner, with or without conftest)."""
    for frame in traceback.extract_stack():
        name = (frame.filename or "").replace("\\", "/")
        if "/unittest/" in name or "/_pytest/" in name:
            return True
    return False


def _real_test_roots() -> list[Path]:
    """The real ~/Documents/TEST, for HOME and for the login account (tests may point HOME elsewhere)."""
    homes = [Path.home()]
    try:
        import pwd

        homes.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    except (ImportError, KeyError, OSError, AttributeError):
        pass
    found: list[Path] = []
    for home in homes:
        root = home / "Documents" / "TEST"
        if root not in found:
            found.append(root)
    return found


def test_root() -> Path:
    """TRT_TEST_ROOT, else ~/Documents/TEST for the app.

 Under a test runner with no TRT_TEST_ROOT (a targeted ``python -m unittest test_x`` skips conftest) the real
 ~/Documents/TEST is never used: this process gets one private temp TEST root instead, so a test can never
 write or replace files in the real TEST tree (2026-11-16, TEST-root wipe follow-up).
 """
    override = os.environ.get("TRT_TEST_ROOT")
    if override:
        return Path(override)
    if _under_test_runner():
        global _PRIVATE_TEST_ROOT
        if _PRIVATE_TEST_ROOT is None or not _PRIVATE_TEST_ROOT.is_dir():
            made = Path(tempfile.mkdtemp(prefix="trt-test-root-"))
            _PRIVATE_TEST_ROOT = made / "TEST"
            _PRIVATE_TEST_ROOT.mkdir(parents=True, exist_ok=True)
            atexit.register(shutil.rmtree, made, True)
        return _PRIVATE_TEST_ROOT
    return Path.home() / "Documents" / "TEST"


def refuse_test_root(path: object) -> None:
    """Raise TestRootRefused when ``path`` is the real TEST root, one of its topic folders, or above them.

 Production cleanup calls this before any rmtree, so no reset or cleanup can wipe ~/Documents/TEST or
 ~/Documents/TEST/estimator (and the td-* evidence folders in it).
 """
    try:
        target = Path(os.fspath(path)).expanduser().resolve()
    except (OSError, TypeError, ValueError):
        raise TestRootRefused(f"Refusing to remove an unreadable path: {path!r}")
    for root in _real_test_roots():
        protected = [root] + [root / topic for topic in TEST_TOPICS]
        for guard in protected:
            try:
                guard_r = guard.resolve()
            except OSError:
                continue
            if target == guard_r or guard_r.is_relative_to(target):
                raise TestRootRefused(
                    f"Refusing to remove {target}: it is (or holds) the TEST folder {guard_r}. "
                    "Throwaway test files go in a temp folder, never the real ~/Documents/TEST."
                )


def safe_rmtree(path: object) -> None:
    """shutil.rmtree, after refuse_test_root."""
    refuse_test_root(path)
    shutil.rmtree(Path(os.fspath(path)))


def sandbox(topic: str) -> Path:
    """~/Documents/TEST/<topic>/ — created if missing."""
    name = (topic or "other").strip().lower().replace(" ", "-")
    if name not in TEST_TOPICS:
        name = "other"
    path = test_root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


# --- Permanent fixtures (tracked in the estimator tree; never under ~/Documents/TEST) ---
FIXTURES = Path(__file__).resolve().parent / "fixtures"


class FixturesMissing(AssertionError):
    """Raised (never skipped) when a permanent fixture is missing."""


def _fx_key(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def fixture_texts() -> list[dict]:
    import json
    f = FIXTURES / "texts.json"
    if not f.is_file():
        raise FixturesMissing(f"fixtures missing: {f} (run tools/gen_fixtures.py; see fixtures/README.md)")
    return json.loads(f.read_text(encoding="utf-8"))["texts"]


def fixture_for_job(job: str) -> dict:
    import json
    f = FIXTURES / "takeoff" / f"{_fx_key(job)}.json"
    if not f.is_file():
        raise FixturesMissing(f"fixture missing for job {job!r}: {f}")
    return json.loads(f.read_text(encoding="utf-8"))


def fixture(name: str) -> dict:
    """name = 'extra:<n>' / 'smoke:<nn>' from texts.json, or 'golden:<stem>' (job read from golden/<stem>.json)."""
    import json
    if name.startswith("golden:"):
        g = Path(__file__).resolve().parent / "golden" / f"{name[7:]}.json"
        return fixture_for_job(json.loads(g.read_text(encoding="utf-8"))["job"])
    for t in fixture_texts():
        if t["name"] == name:
            return fixture_for_job(t["job"])
    raise FixturesMissing(f"no frozen text named {name!r} in fixtures/texts.json")


def file_fingerprint(path: Path) -> str:
    """SHA-256 of the file on disk. A missing or empty file has no fingerprint."""
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(file)
    data = file.read_bytes()
    if not data:
        raise FileNotFoundError(file)
    return hashlib.sha256(data).hexdigest()


def assert_on_disk_fingerprint(test, path: Path, expected, msg: str = "") -> str:
    """One read. The digest must match a pinned expected value.

 ``expected`` is one digest or several allowed digests. A different file
 fails the test. Missing or empty fails before the comparison.
 """
    digest = file_fingerprint(path)
    if isinstance(expected, (tuple, list, set, frozenset)):
        allowed = tuple(expected)
    else:
        allowed = (expected,)
    test.assertIn(digest, allowed, msg or str(path))
    return digest


def all_fixtures() -> list[dict]:
    texts = fixture_texts()
    out = [fixture_for_job(t["job"]) for t in texts]
    if len(out) != len(texts) or not out:
        raise FixturesMissing("fixtures incomplete")
    return out
