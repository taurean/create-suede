"""A Tangled for the tests: `tests/stand-ins/tangled`, which the hands-on tester uses too, run in this process, with a
repository `pantry` of `ada.example` in which Suede's account is a collaborator."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import agents, cli, identity, lib, tangled
from tests.copies import built, copy_into
from tests.test_checks_and_gate import GOOD_BODY

STAND_IN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stand-ins", "tangled")


def load_stand_in():
    loader = importlib.machinery.SourceFileLoader("stand_in_tangled", STAND_IN)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("stand_in_tangled", loader))
    loader.exec_module(module)
    return module


stand_in = load_stand_in()
ADA, SUEDE, BOB, STUDIO = stand_in.ADA, stand_in.SUEDE, stand_in.BOB, stand_in.STUDIO
ORIGIN = "git@tangled.org:ada.example/pantry"
PASSWORD = "open-sesame"
AS_SUEDE = {identity.SWITCH: identity.SUEDE, "CLAUDE_CODE_SESSION_ID": "a-session"}


def git(cwd, *args, **more):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          universal_newlines=True, **more).stdout.strip()


def commit(cwd, name, text="x\n", message=None):
    path = os.path.join(cwd, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    git(cwd, "add", "-A")
    git(cwd, "commit", "-q", "-m", message or "Add " + name)
    return git(cwd, "rev-parse", "HEAD")


def environment(base):
    """What makes git and Suede find the Tangled in `base`, on top of the git settings that every test has."""
    folder = os.path.join(base, "tangled")
    return dict(identity.with_git_settings(dict(os.environ), [("url.%s/knot/.insteadOf" % folder, "git@tangled.org:")]),
                STAND_IN_TANGLED=folder)


def start(args, env, _seconds, text):
    """What `tangled.start` does, without a process."""
    try:
        said = stand_in.answer(args, env, text)
    except stand_in.Refused as refused:
        return subprocess.CompletedProcess(args, refused.code, "", str(refused) + "\n")
    except stand_in.Warned as warned:
        return subprocess.CompletedProcess(args, 0, "", "Warning: %s\n" % warned)
    return subprocess.CompletedProcess(args, 0, said if isinstance(said, str) else json.dumps(said), "")


def layout(base, object_format="sha1"):
    """The project `pantry` with its origin on Tangled, and the task `list` on `worktree-list`, not pushed yet."""
    env = environment(base)
    ada = dict(env, TANGLED_STATE_DIR=os.path.join(env["STAND_IN_TANGLED"], "login"))
    state = os.path.join(base, "state")
    for args, whose in ((["auth", "login", "ada.example", "--password", PASSWORD], ada),
                        (["auth", "login", "suede.example", "--password", PASSWORD],
                         dict(env, TANGLED_STATE_DIR=os.path.join(state, identity.LOGIN))),
                        (["repo", "create", "pantry", "--spindle", "did:web:spindle.example"],
                         dict(ada, STAND_IN_OBJECT_FORMAT=object_format)),
                        (["repo", "collaborator", "add", "suede.example", "--repo", "ada.example/pantry"], ada)):
        stand_in.answer(args, whose)
    stand_in.save(os.path.join(state, identity.RECORD),
                  {"handle": "suede.example", "did": SUEDE, "key": os.path.join(base, "suede-key")})
    repo = os.path.join(base, "pantry")
    git(base, "init", "-q", "-b", "main", "--object-format=" + object_format, repo)
    git(repo, "config", "user.email", "ada@example.com")
    git(repo, "config", "user.name", "Ada")
    git(repo, "remote", "add", "origin", ORIGIN)
    commit(repo, ".tangled/workflows/suede-ci.yml", "when: []\n", "Start")
    git(repo, "push", "-q", "origin", "main", env=env)
    git(repo, "fetch", "-q", "origin", env=env)
    worktree = os.path.join(repo, ".claude", "worktrees", "list")
    git(repo, "worktree", "add", "-q", "--no-track", worktree, "-b", "worktree-list", "origin/main")
    commit(worktree, "list.txt")
    os.remove(os.path.join(env["STAND_IN_TANGLED"], "calls"))


def layout_with_a_pull_request(base):
    """The task's branch is pushed, and Suede opened its pull request, which is green."""
    layout(base)
    env, worktree = environment(base), os.path.join(base, "pantry", ".claude", "worktrees", "list")
    git(worktree, "push", "-q", "origin", "HEAD:refs/heads/worktree-list", env=env)
    git(worktree, "fetch", "-q", "origin", env=env)
    stand_in.answer(["pull", "create", "--title", "Add the list", "--body", "-", "--from", "worktree-list", "--to",
                     "main", "--repo", "ada.example/pantry"],
                    dict(env, TANGLED_STATE_DIR=os.path.join(base, "state", identity.LOGIN)),
                    GOOD_BODY + "\n<!-- suede: tier=R1 task=list -->\n")


def layout_sha256(base):
    layout(base, "sha256")


class WithTangled(unittest.TestCase):
    """Each test's own copy of the project and its Tangled. Suede acts, unless a test says `with self.as_ada():`."""
    layout = staticmethod(layout)

    @classmethod
    def setUpClass(cls):
        built(cls.layout)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        copy_into(self.base, self.layout)
        self.folder = os.path.join(self.base, "tangled")
        self.repo = os.path.join(self.base, "pantry")
        self.worktree = os.path.join(self.repo, ".claude", "worktrees", "list")
        self.knot = os.path.join(self.folder, "knot", "ada.example", "pantry")
        self.patch(mock.patch.dict(os.environ, dict(environment(self.base), **AS_SUEDE)))
        self.patch(mock.patch.object(lib, "STATE_DIR", os.path.join(self.base, "state")))
        self.patch(mock.patch.dict(os.environ, SUEDE_PROJECTS=os.path.join(self.base, "projects.json")))
        self.patch(mock.patch.object(tangled, "start", start))
        self.patch(mock.patch.object(tangled, "SECONDS_TO_SHOW", 0))
        self.patch(mock.patch.object(agents, "listed", return_value=([], "")))
        tangled.forget()
        self.addCleanup(tangled.forget)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.worktree)

    def suede(self, *argv):
        """Runs a command as `suede` does; returns what it printed, or fails the test with why it stopped."""
        said, stopped = self.suede_ends(*argv)
        self.assertIsNone(stopped, said)
        return said

    def refused(self, *argv):
        """Why the command stopped."""
        said, stopped = self.suede_ends(*argv)
        self.assertIsNotNone(stopped, said)
        return stopped

    def suede_ends(self, *argv):
        tangled.forget()
        printed, stopped = io.StringIO(), None
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            try:
                cli.main(list(argv))
            except SystemExit as error:
                stopped = str(error)
        self.printed = printed.getvalue()
        return self.printed, stopped

    def patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    @contextlib.contextmanager
    def as_ada(self):
        with mock.patch.dict(os.environ):
            for name in AS_SUEDE:
                del os.environ[name]
            tangled.forget()
            yield
        tangled.forget()

    @property
    def file(self):
        return os.path.join(self.folder, "repositories", "ada.example.pantry.json")

    def on_tangled(self):
        """What Tangled holds of the repository."""
        return stand_in.load(self.file)

    def change(self, **facts):
        stand_in.save(self.file, dict(self.on_tangled(), **facts))

    def ticket(self, key="1"):
        return self.on_tangled()["tickets"][key]

    def change_ticket(self, key="1", **facts):
        tickets = self.on_tangled()["tickets"]
        tickets[key].update(facts)
        self.change(tickets=tickets)

    def ask_as(self, did, *args, text=None):
        """Someone uses `tangled` or the web by themselves."""
        folder = os.path.join(self.folder, "logins", did.rsplit(":", 1)[-1])
        env = dict(os.environ, TANGLED_STATE_DIR=folder)
        env.pop("TANGLED_USER", None)
        stand_in.answer(["auth", "login", did, "--password", PASSWORD], env)
        return stand_in.answer(list(args) + ["--repo", "ada.example/pantry"], env, text)

    def push(self, branch="worktree-list"):
        git(self.worktree, "push", "-q", "-f", "origin", "HEAD:refs/heads/" + branch)
        return git(self.worktree, "rev-parse", "HEAD")

    def base_moves(self, name="elsewhere.txt", message=None):
        """Someone else pushes to the base, from a clone of their own."""
        clone = os.path.join(self.base, "clone-of-" + name)
        git(self.base, "clone", "-q", "-c", "user.name=Ada", "-c", "user.email=ada@example.com", self.knot, clone)
        pushed = commit(clone, name, message=message)
        git(clone, "push", "-q", "origin", "main")
        return pushed

    def base_head(self):
        return git(self.knot, "rev-parse", "main")

    def calls(self):
        """Each call as `<DID> <arguments>`."""
        return (lib.read_if_there(os.path.join(self.folder, "calls")) or "").splitlines()

    def goes_offline(self):
        open(os.path.join(self.folder, "offline"), "w").close()

    def suedes_login(self, status):
        """Suede's login has another status, or is gone when it is None."""
        path = os.path.join(self.base, "state", identity.LOGIN, "accounts.json")
        if status is None:
            os.remove(path)
        else:
            stand_in.save(path, [dict(login, status=status, valid=False) for login in stand_in.load(path)])
