"""Nothing private ships: no org hosts, no personal emails, no maintainer-private terms. No org needed."""
import os
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", "sf-error-rca-data", "results", ".sf", ".sfdx"}
TEXT_SUFFIXES = {".md", ".py", ".txt", ".json", ".html", ".yml", ".yaml", ".xml", ".cls", ".trigger", ".sh", ""}

# Maintainers can list private words (company, org, people) in a file that is never committed:
# one term per line; "author:<word>" terms are allowed only in AUTHOR_FILES.
PRIVATE_TERMS = pathlib.Path(os.environ.get(
    "SF_RCA_PRIVATE_TERMS", str(pathlib.Path.home() / ".config" / "salesforce-error-rca" / "private-terms.txt")))
AUTHOR_FILES = {"LICENSE", "README.md", "plugin.json", "marketplace.json"}
HOST = re.compile(r"[a-z0-9-]+\.(?:my\.salesforce\.com|lightning\.force\.com|my\.site\.com|force\.com)", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org", "users.noreply.github.com")


def repo_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.endswith("-workspace")]
        for name in filenames:
            path = pathlib.Path(dirpath) / name
            if path.suffix in TEXT_SUFFIXES and path.name != "test_privacy.py":
                yield path


def read(path):
    return path.read_text(encoding="utf-8", errors="replace")


def private_terms():
    if not PRIVATE_TERMS.is_file():
        return None
    terms = []
    for line in PRIVATE_TERMS.read_text(encoding="utf-8").splitlines():
        line = line.strip().lower()
        if line and not line.startswith("#"):
            author = line.startswith("author:")
            terms.append((line.split(":", 1)[1] if author else line, author))
    return terms


def tokens(text):
    found = set(re.findall(r"[a-z0-9_]+", text.lower()))
    for token in list(found):
        found.update(part for part in token.split("_") if part)
    return found


class PrivacyTest(unittest.TestCase):
    def test_no_org_hosts(self):
        for path in repo_files():
            hits = [h for h in HOST.findall(read(path)) if not h.lower().startswith(("example.", "login.", "test."))]
            self.assertEqual(hits, [], str(path.relative_to(ROOT)))

    def test_no_personal_emails(self):
        for path in repo_files():
            hits = [e for e in EMAIL.findall(read(path)) if not e.lower().endswith(ALLOWED_EMAIL_DOMAINS)]
            self.assertEqual(hits, [], str(path.relative_to(ROOT)))

    def test_no_private_terms(self):
        terms = private_terms()
        if terms is None:
            self.skipTest("no private term list at " + str(PRIVATE_TERMS))
        for path in repo_files():
            text = read(path)
            lowered, words = text.lower(), tokens(text)
            for term, author in terms:
                if author and path.name in AUTHOR_FILES:
                    continue
                hit = term in words if re.fullmatch(r"[a-z0-9_]+", term) else term in lowered
                # never print the term itself: CI logs are public
                self.assertFalse(hit, "private term found in %s (see your private term list)" % path.relative_to(ROOT))


if __name__ == "__main__":
    unittest.main()
