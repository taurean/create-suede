"""A Tangled for the tests: `tests/stand-ins/tangled-services`, which the hands-on tester uses too, run in this process, with a
repository `pantry` of `ada.example` in which Suede's account is a collaborator."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import agents, cli, identity, lib, tangled, tangled_client, tangled_session
from tests.copies import built, copy_into
from tests.test_checks_and_gate import GOOD_BODY

STAND_INS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stand-ins")
STAND_IN = os.path.join(STAND_INS, "tangled-services")


def load_stand_in():
    loader = importlib.machinery.SourceFileLoader("stand_in_tangled", STAND_IN)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("stand_in_tangled", loader))
    loader.exec_module(module)
    return module


stand_in = load_stand_in()
ADA, SUEDE, BOB, STUDIO = stand_in.ADA, stand_in.SUEDE, stand_in.BOB, stand_in.STUDIO
NO_KEY = "a key"
ORIGIN = "git@tangled.org:ada.example/pantry"
AS_SUEDE = {identity.SWITCH: identity.SUEDE, "CLAUDE_CODE_SESSION_ID": "a-session"}


def send(verb, url, headers, body=None):
    """What `tangled_client.send` does, with the stand-in in this process."""
    found = stand_in.answer(os.environ["STAND_IN_TANGLED"], verb, url, headers, (body or b"").decode())
    if found is None:
        raise tangled_client.unreached(url.split("/")[2])
    return tangled_client.Response(found[0], {name.lower(): text for name, text in found[1].items()}, found[2].encode())


def listen(url, headers):
    return tangled_client.heard(send("GET", url, headers), url.split("/")[2])


def without_signatures():
    """For tests that are not about the proofs: making one and checking it start a process each."""
    return (mock.patch.object(tangled_session, "_signature", lambda _key, _text: ""),
            mock.patch.object(stand_in.Services, "proved", lambda *_args: NO_KEY))


def on_services(signs=True):
    """What has the client ask the stand-in, for as long as a test runs."""
    return (mock.patch.object(tangled_client, "send", send), mock.patch.object(tangled_client, "listen", listen),
            *(() if signs else without_signatures()))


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


def layout(base, object_format="sha1"):
    """The project `pantry` with its origin on Tangled, and the task `list` on `worktree-list`, not pushed yet."""
    env = environment(base)
    folder, state = env["STAND_IN_TANGLED"], os.path.join(base, "state")
    services = stand_in.Services(folder)
    with mock.patch.dict(os.environ, STAND_IN_OBJECT_FORMAT=object_format):
        pantry = services.make(ADA, "pantry")
    services.keep(dict(services.repository(pantry, ADA), collaborators=[SUEDE]))
    for handle, whose in (("ada.example", tangled_session.PERSON), ("suede.example", identity.SUEDE)):
        stand_in.sign_in(folder, handle, os.path.join(state, identity.SESSIONS, whose))
        stand_in.change_sessions(folder, handle, key=NO_KEY)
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


def layout_with_a_pull_request(base):
    """The task's branch is pushed, and Suede opened its pull request, which is green."""
    layout(base)
    env, worktree = environment(base), os.path.join(base, "pantry", ".claude", "worktrees", "list")
    git(worktree, "push", "-q", "origin", "HEAD:refs/heads/worktree-list", env=env)
    git(worktree, "fetch", "-q", "origin", env=env)
    Everyone(env["STAND_IN_TANGLED"]).opens_pull_request(
        SUEDE, "Add the list", GOOD_BODY + "\n<!-- suede: tier=R1 task=list -->\n", git(worktree, "rev-parse", "HEAD"),
        "worktree-list")


class Everyone:
    """What people do on Tangled by themselves, on the web or with another program, in `ada.example/pantry`."""

    def __init__(self, folder):
        self.services = stand_in.Services(folder)

    def _write(self, who, collection, record, **more):
        pantry = self.services.called("ada.example/pantry")
        written = self.services.records(pantry, who, "createRecord" if "rkey" not in more else "putRecord", dict(
            more, collection=collection, record=dict(record, createdAt=self.services.now(pantry))))
        return written["uri"].rpartition("/")[2]

    def files_issue(self, who, title, body, **more):
        """Returns the key."""
        return self._write(who, stand_in.TICKET, dict(more, title={"text": title}, body={"text": body}, state="open"))

    def comments(self, who, key, text):
        pantry = self.services.called("ada.example/pantry")
        subject = "at://%s/%s/%s" % (pantry["did"], stand_in.TICKET, key)
        self._write(who, stand_in.COMMENT, {"subject": {"uri": subject}, "body": {"text": text}})

    def opens_pull_request(self, who, title, body, head, branch):
        key = self.files_issue(who, title, body, targetBranch="main")
        self.submits(who, key, head, branch)
        return key

    def submits(self, who, key, head, branch="worktree-list"):
        pantry = self.services.called("ada.example/pantry")
        base = stand_in.git(self.services.stored(pantry), "merge-base", "main", head)
        self.services.submit(pantry, who, {"ticket": key, "base": {"oid": base}, "head": {"oid": head},
                                           "sourceBranch": branch})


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
        for patcher in on_services(signs=False):
            self.patch(patcher)
        self.everyone = Everyone(self.folder)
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

    def tickets(self):
        """The issues and pull requests, by key, each in fewer words than its records have."""
        records = self.on_tangled()["records"]
        found = {}
        for name, held in records.items():
            collection, _, key = name.partition("/")
            if collection == stand_in.TICKET:
                value = held["value"]
                found[key] = dict({
                    "author": held["author"], "title": value["title"]["text"], "body": value.get("body", {}).get("text", ""),
                    "state": value["state"], "labels": [label["key"] for label in value.get("tangledLabels", [])],
                    "comments": [{"body": said["value"]["body"]["text"], "editor": said["author"], "revision": said[
                        "value"].get("embed", {}).get("commit", {}).get("oid")} for said in records.values()
                        if said["value"].get("subject", {}).get("uri", "").endswith("/" + name)]},
                    **({"rounds": held["rounds"]} if "rounds" in held else {}))
        return found

    def ticket(self, key="1"):
        return self.tickets()[key]

    def change_ticket(self, key="1", state=None, body=None, labels=None):
        records = self.on_tangled()["records"]
        held = records["%s/%s" % (stand_in.TICKET, key)]
        value = held["value"]
        value.update({name: given for name, given in (
            ("state", state), ("body", None if body is None else {"text": body}),
            ("tangledLabels", None if labels is None else [{"key": key} for key in labels])) if given is not None})
        held["cid"] = stand_in.cid(value)
        self.change(records=records)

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

    def requests(self):
        """Every request, as `<DID of who made it> <verb> <host> <method or path>`, with the status of a refusal."""
        return (lib.read_if_there(os.path.join(self.folder, "requests")) or "").splitlines()

    def goes_offline(self):
        open(os.path.join(self.folder, "offline"), "w").close()

    def comes_back(self):
        os.remove(os.path.join(self.folder, "offline"))

    def ends_login(self, handle="suede.example"):
        """As the server ends one some days after the sign-in."""
        stand_in.change_sessions(self.folder, handle, ends=0, ended=True)

    def loses_login(self, whose=identity.SUEDE):
        shutil.rmtree(os.path.join(self.base, "state", identity.SESSIONS, whose))
