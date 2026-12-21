"""A person's Mac for the tests of the commands they type: projects with an origin and tasks, and the stand-in for
GitHub, run in this process."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from suede import cli, lib
from tests.copies import built, copy_into
from tests.github import GitHub, stand_in


def git(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def write(folder, path, text):
    os.makedirs(os.path.dirname(os.path.join(folder, path)), exist_ok=True)
    with open(os.path.join(folder, path), "w") as handle:
        handle.write(text)


def commit(folder, message, **files):
    """Commits `files`, given as their text by name, or one file named after the message."""
    for name, text in (files or {message.replace(" ", "-"): message}).items():
        write(folder, name, text)
    git(folder, "add", "--all")
    git(folder, "commit", "-q", "-m", message)
    return git(folder, "rev-parse", "HEAD")


def developer_folder(base):
    """The project `pantry`, released as 1.0.0, with the pushed task `42-recipe-search`."""
    pantry, origin = os.path.join(base, "home", "Developer", "pantry"), os.path.join(base, "origins", "pantry.git")
    os.makedirs(pantry)
    git(base, "init", "-q", "--bare", "-b", "main", origin)
    git(pantry, "init", "-q", "-b", "main")
    git(pantry, "config", "user.email", "someone@example.com")
    git(pantry, "config", "user.name", "Someone")
    git(pantry, "config", "core.excludesFile", os.devnull)
    git(pantry, "remote", "add", "origin", origin)
    commit(pantry, "First", **{"package.json": '{"name": "pantry", "version": "1.0.0"}\n',
                               ".gitignore": "node_modules/\nsecret.txt\n.claude/worktrees/\n"})
    git(pantry, "tag", "-a", "-m", "1.0.0", "1.0.0")
    git(pantry, "push", "-q", "--tags", "-u", "origin", "main")
    task = add_task(pantry, "42-recipe-search", 42)
    commit(task, "Search recipes")
    git(task, "push", "-q", "-u", "origin", "worktree-42-recipe-search")


def add_task(checkout, name, issue=None):
    """A worktree as `suede start` makes it."""
    folder, branch = os.path.join(checkout, ".claude", "worktrees", name), "worktree-" + name
    git(checkout, "worktree", "add", "-q", "--no-track", "-b", branch, folder, "origin/main")
    if issue:
        git(checkout, "config", "branch.%s.suede-issue" % branch, str(issue))
    return folder


class Mac(unittest.TestCase):
    layout = staticmethod(developer_folder)

    @classmethod
    def setUpClass(cls):
        built(cls.layout)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        copy_into(self.base, self.layout)
        self.home = os.path.join(self.base, "home")
        self.pantry = os.path.join(self.home, "Developer", "pantry")
        self.task = os.path.join(self.pantry, ".claude", "worktrees", "42-recipe-search")
        self.github = GitHub(os.path.join(self.base, "github"))
        at_home = os.path.join(self.home, "Developer", "@home")
        for name, value in (("HOME", self.home), ("AT_HOME", at_home), ("STATE_DIR", os.path.join(self.home, ".suede"))):
            self.patch(lib, name, value)
        self.patch(subprocess, "run", self.program(subprocess.run))
        # What `claude agents --json` lists.
        self.sessions = []
        environment = mock.patch.dict(os.environ, {
            "SHELL": "/bin/zsh", "SUEDE_PROJECTS": os.path.join(at_home, "projects.json")})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("SUEDE_MOVE_TO", "ZDOTDIR"):
            os.environ.pop(name, None)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.pantry)
        write(at_home, "projects.json", json.dumps({"pantry": self.pantry}))
        with self.on_github() as pantry:
            pantry["issues"]["42"] = {"title": "Add recipe search", "state": "OPEN", "body": ""}

    def patch(self, module, name, value):
        patcher = mock.patch.object(module, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def program(self, run):
        def run_or_stand_in(command, *args, **kwargs):
            if isinstance(command, list) and command[0] == "gh":
                return self.github.run(command[1:], kwargs.get("cwd") or os.getcwd())
            if isinstance(command, list) and command[:2] == ["claude", "agents"]:
                return subprocess.CompletedProcess(command, 0, json.dumps(self.sessions), "")
            return run(command, *args, **kwargs)
        return run_or_stand_in

    def register(self, **projects):
        cli.write_projects(dict(cli.read_projects(), **projects))

    @contextlib.contextmanager
    def on_github(self, project="pantry"):
        """What GitHub knows about the project, to read or change."""
        found = stand_in.Project(self.github.folder, os.path.join(self.base, "origins", project + ".git"))
        yield found.data
        found.save()

    def open_pr(self, branch="worktree-42-recipe-search", body="Closes #42\n", **facts):
        """Returns the number of a new pull request for a branch that is on origin."""
        with self.on_github() as project:
            number = max([0] + [int(key) for kind in ("issues", "prs") for key in project[kind]]) + 1
            project["prs"][str(number)] = dict({"title": "Add recipe search", "body": body, "state": "OPEN",
                                                "isDraft": False, "headRefName": branch, "baseRefName": "main",
                                                "comments": []}, **facts)
        return number

    def merge_on_github(self, number, cwd=None):
        """Merges it by squash, as the button on GitHub does."""
        done = self.github.run(["pr", "merge", str(number), "--squash"], cwd or self.pantry)
        self.assertEqual(done.returncode, 0, done.stderr)

    def record(self, task="42-recipe-search", **facts):
        """A task record as `suede dispatch` leaves one."""
        worktree = os.path.join(self.pantry, ".claude", "worktrees", task)
        with lib.changed_state("tasks") as tasks:
            tasks["pantry-" + task] = dict({
                "project": "pantry", "repo": self.pantry, "task": task, "role": "build", "worktree": worktree,
                "tier": "R1", "size": "M", "estimate_min": 10, "started": int(time.time()), "status": "running"}, **facts)

    def suede(self, *args):
        """What the command prints, and its exit code. A refusal is printed too."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            try:
                cli.main(list(args))
            except SystemExit as end:
                if isinstance(end.code, str):
                    print(end.code)
                    return said.getvalue(), 1
                return said.getvalue(), end.code or 0
        return said.getvalue(), 0
