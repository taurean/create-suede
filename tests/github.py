"""A GitHub for the tests of the backup: `tests/stand-ins/gh`, which the hands-on tester uses too, run in this process,
and a gitleaks that finds one made-up word."""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import unittest
from unittest import mock

from suede import backup, lib
from tests import places

SECRET = "made-up-secret"
STAND_IN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stand-ins", "gh")


def load_stand_in():
    loader = importlib.machinery.SourceFileLoader("stand_in_gh", STAND_IN)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("stand_in_gh", loader))
    loader.exec_module(module)
    return module


stand_in = load_stand_in()


class GitHub:
    """What the stand-in's folder holds. `signed_in` is False while nobody is."""

    def __init__(self, folder):
        self.folder = folder
        self.signed_in = True

    def run(self, args, cwd=None):
        try:
            answer = stand_in.answer(args, self.folder if self.signed_in else None, cwd)
        except stand_in.Refused as refused:
            return subprocess.CompletedProcess(args, refused.code, "", str(refused) + "\n")
        return subprocess.CompletedProcess(args, 0, answer if isinstance(answer, str) else json.dumps(answer), "")

    def git(self, *args):
        return places.git_run(["git", "--git-dir", os.path.join(self.folder, "repository.git"), "-c", "user.name=other",
                               "-c", "user.email=other@localhost"] + list(args), check=True, stdout=subprocess.PIPE,
                              universal_newlines=True).stdout.strip()

    def has_repository(self):
        return os.path.exists(os.path.join(self.folder, "repository.json"))

    def change(self, **facts):
        repository = dict(stand_in.read(self.folder), **facts)
        with open(os.path.join(self.folder, "repository.json"), "w") as handle:
            json.dump(repository, handle)

    def delete(self):
        os.remove(os.path.join(self.folder, "repository.json"))
        shutil.rmtree(os.path.join(self.folder, "repository.git"))

    def goes_offline(self):
        open(os.path.join(self.folder, "offline"), "w").close()

    def comes_back(self):
        os.remove(os.path.join(self.folder, "offline"))

    def files(self):
        """Each file on `main`, with its text."""
        if not self.has_repository() or not self.git("for-each-ref"):
            return {}
        return {path: self.git("show", "main:" + path) for path in self.git("ls-tree", "-r", "--name-only", "main")
                .splitlines()}

    def commits(self):
        return self.git("rev-list", "main").splitlines()

    def other_mac_pushes(self):
        self.git("update-ref", "refs/heads/main",
                 self.git("commit-tree", "main^{tree}", "-p", "main", "-m", "From another Mac"))

    def calls(self):
        return (lib.read_if_there(os.path.join(self.folder, "calls")) or "").splitlines()


def gitleaks(scratch, _rules):
    """Finds SECRET in what `run_gitleaks` is given, and like gitleaks passes over a `gitleaks.toml`."""
    found = []
    for folder, _, names in os.walk(os.path.join(scratch, "scan")):
        for name in names:
            path = os.path.join(folder, name)
            if name != "gitleaks.toml" and SECRET in lib.read_if_there(path):
                found.append({"File": os.path.relpath(path, scratch), "RuleID": "made-up-rule"})
    return found


class WithGitHub(unittest.TestCase):
    """Call `self.use_github(folder)` in `setUp`."""

    def use_github(self, folder):
        self.github = GitHub(folder)
        for name, stand_in_for in (("run_gh", self.github.run), ("run_gitleaks", gitleaks)):
            patcher = mock.patch.object(backup, name, stand_in_for)
            patcher.start()
            self.addCleanup(patcher.stop)
