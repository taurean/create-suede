"""The names of files that hold secrets, as the guard and the backup know them."""
import re
from typing import Optional

SAFE_ENV_SUFFIXES = {"example", "sample", "template", "dist", "defaults", "schema"}
ENV_FILE = re.compile(r"(?<![\w.-])\.env((?:\.[\w-]+)*)(?![\w-])")
VARS_FILE = re.compile(r"(?<![\w.-])(?:\.[\w-]+)+\.vars((?:\.[\w-]+)*)(?![\w-])")
SECRET_PATTERNS = [
    (re.compile(r"(?<![\w.-])\.envrc\b"), ".envrc"),
    (re.compile(r"(?<![\w-])id_(?:rsa|dsa|ecdsa|ed25519)\b"), "an SSH private key"),
    (re.compile(r"(?<![\w.-])\.ssh\b"), "~/.ssh"),
    (re.compile(r"(?<![\w.-])\.gnupg\b"), "~/.gnupg"),
    (re.compile(r"\.aws/(?:credentials|sso)\b"), "AWS credentials"),
    (re.compile(r"(?<![\w.-])\.(?:netrc|pypirc|git-credentials)\b"), "a credentials file"),
    (re.compile(r"\.config/gh/hosts\.yml"), "the GitHub CLI token file"),
    (re.compile(r"\.docker/config\.json"), "Docker credentials"),
    (re.compile(r"\.kube/config\b"), "the kubeconfig"),
    (re.compile(r"(?:~|\$HOME|\$\{HOME\}|/Users/[\w.-]+|/home/[\w.-]+)/\.npmrc\b"), "the user-level .npmrc"),
    (re.compile(r"(?i)(?:private|secret|id_)[\w.-]*\.(?:pem|key)\b"), "a private key"),
    (re.compile(r"\.(?:p12|pfx)\b"), "a key store"),
]


def secret_in(text: str) -> Optional[str]:
    for file_pattern, kind in ((ENV_FILE, ".env"), (VARS_FILE, ".vars")):
        for match in file_pattern.finditer(text):
            suffix = match.group(1).rsplit(".", 1)[-1]
            if suffix not in SAFE_ENV_SUFFIXES:
                return "%s files hold secrets" % kind
    for pattern, label in SECRET_PATTERNS:
        if pattern.search(text):
            return "%s holds credentials" % label
    return None
