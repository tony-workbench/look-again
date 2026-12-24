"""Masks what looks like a secret in a piece of text before it is kept: key-shaped strings,
Authorization headers, logins inside a URL, and email addresses. KEYS is also what
tests/test_no_secrets_in_tree.py looks for in every file of the repository."""

from __future__ import annotations

import re

MASK = "[removed]"
KEYS = {
    "Google API key": re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    "Google OAuth access token": re.compile(r"\bAQ\.[0-9A-Za-z_-]{20,}"),
    "Google OAuth refresh token": re.compile(r"\b1//0[0-9A-Za-z_-]{20,}"),
    "Anthropic API key": re.compile(r"sk-ant-[0-9A-Za-z_-]{20,}"),
    "OpenAI API key": re.compile(r"\bsk-(?:proj-|svcacct-)?[0-9A-Za-z_-]{20,}"),
    "GitHub token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{30,}|\bgithub_pat_[0-9A-Za-z_]{22,}"),
    "Slack token": re.compile(r"\bxox[abposr]-[0-9A-Za-z-]{10,}"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private key block": re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----"),
}
_PATTERNS = (
    (re.compile(KEYS["private key block"].pattern + r"[\s\S]*?(?:-----END [A-Z ]+-----|\Z)"), MASK),  # with what it holds
    *((pattern, MASK) for pattern in KEYS.values()),
    (re.compile(r"(?i)\b(bearer|basic|key)\s+[A-Za-z0-9._~+/:=-]{8,}"), rf"\1 {MASK}"),
    (re.compile(r"(?i)(\b[\w-]*(?:api[_-]?key|token|secret|password|authorization)[\"']?\s*[=:]\s*[\"']?)[^\s\"',;&]+"),
     rf"\1{MASK}"),
    (re.compile(r"(\w+://)[^/\s:@]+:[^/\s@]+@"), rf"\1{MASK}@"),
    (re.compile(r"\b(?:sk|pk|rk|ghp|gho|xox[bap])[-_][A-Za-z0-9_-]{12,}|\bAIza[A-Za-z0-9_-]{20,}"), MASK),
    (re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[0-9a-f]{16,}\b", re.I), MASK),
    (re.compile(r"\b[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b"), MASK),
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), MASK),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), MASK),
)  # fmt: skip


def redact(text: str, limit: int = 300) -> str:
    """The text with secrets masked, at most `limit` characters."""
    for pattern, put in _PATTERNS:
        text = pattern.sub(put, text)
    return text if len(text) <= limit else text[:limit] + "..."
