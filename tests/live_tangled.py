#!/usr/bin/env python3
"""Checks Suede's client against the real Tangled, for the owner to run once before a release that changes it.

  python3 tests/live_tangled.py <your handle> <Suede's handle> <path of Suede's ssh key>

Both accounts are asked for in the browser. It makes a private repository for you and lets Suede in. There Suede opens an
issue and a pull request, waits for its CI and merges it. You push with the ssh key that git uses for you, and Suede with
its own. Then the repository is deleted. The logins are in a folder of their own inside ~/.suede/tangled, where Claude can
read neither. It does not use or change the ones of this Mac, and it ends its own. Clean-up takes only what it made, also
after a failure or Ctrl-C.

With SUEDE_STAND_IN_FOR_TANGLED set to tests/stand-ins/tangled-services, and HOME to a scratch folder, it runs against
that instead.
"""
import contextlib
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugin", "scripts"))
from suede import git_access, host, identity, lib, on_tangled, tangled, tangled_client, tangled_login, tangled_session  # noqa: E402
from suede.host_types import Failure, NoAccess, NotFound  # noqa: E402

SECONDS_TO_SHOW = 30
CI_SECONDS = 300
WORKFLOW = """when:
  - event: [push, pull_request]
    branch: main

engine: microvm
image: almalinux10

steps:
  - name: Suede checks
    command: echo passed
"""


class Remembering(tangled_client.Client):
    """Knows which records it and the others of its kind put beside the repository, which outlive that."""
    kept = []

    def _pocket(self, verb, what, params=None, body=None):
        if what == "putRecord" and body["collection"] != tangled_client.DECLARATION:
            self.kept.append((self, identity.is_suede(), {name: body[name] for name in ("collection", "rkey")}))
        return super()._pocket(verb, what, params, body)

    @classmethod
    def forget_kept(cls):
        while cls.kept:
            client, is_suedes, record = cls.kept[-1]
            with identity.acting_as_suede() if is_suedes else contextlib.nullcontext(), contextlib.suppress(NotFound):
                client._pocket("POST", "deleteRecord", body=record)
            cls.kept.pop()


class Check:
    def __init__(self, person, suede, key, folder):
        self.person, self.suede, self.key = person, suede, key
        self.checkout = os.path.join(folder, "checkout")
        self.name = "suede-live-check-" + secrets.token_hex(4)
        self.client = None
        self.failed = False

    def step(self, what, does):
        """Prints how it went, and returns whether what comes next can be tried."""
        try:
            does()
        except (Failure, AssertionError, SystemExit, OSError, git_access.Failure,
                subprocess.CalledProcessError) as failure:
            self.failed = True
            print("FAIL  %s\n      %s" % (what, str(failure).replace("\n", "\n      ")), flush=True)
            return False
        print("pass  " + what, flush=True)
        return True

    def run(self):
        steps = (("you signed in as @%s" % self.person, self.sign_in_person),
                 ("Suede signed in as @%s" % self.suede, self.sign_in_suede),
                 ("a private repository was made on %s: %s" % (tangled_client.KNOT, self.name), self.make),
                 ("its knot and the index show it to you", self.read),
                 ("Suede, which was not let in, cannot see it", self.stay_unseen),
                 ("Suede was let in and sees it", self.let_in),
                 ("you pushed its first commit", self.push_first),
                 ("Suede opened an issue", self.open_issue),
                 ("Suede pushed a branch and opened a pull request", self.open_pull_request),
                 ("its CI ran and passed", self.wait_for_ci),
                 ("Suede merged it, which closed the issue", self.merge))
        try:
            all(self.step(*step) for step in steps)
        except KeyboardInterrupt:
            self.failed = True
            print("\nFAIL  stopped with Ctrl-C")
        finally:
            before = signal.signal(signal.SIGINT, signal.SIG_IGN)  # a second Ctrl-C would leave things behind
            print("Cleaning up.", flush=True)
            if self.client:
                self.step("the repository and its attestations are gone", self.delete)
            self.step("both logins ended", self.end_logins)
            signal.signal(signal.SIGINT, before)
        return 1 if self.failed else 0

    def sign_in_person(self):
        tangled_login.in_browser(self.person, tangled_session.store, "The check ends here.")
        self.client = Remembering(tangled_session.acting())

    def sign_in_suede(self):
        def keep(held):
            tangled_session.store(held)
            lib.replace_file(os.path.join(lib.STATE_DIR, identity.RECORD), lib.json_text(
                {"handle": self.suede, "did": held["did"], "key": self.key}))

        with identity.acting_as_suede():
            tangled_login.in_browser(self.suede, keep, "The check ends here.")
            tangled_session.acting()

    def make(self):
        """Ctrl-C waits until it is known what the knot made."""
        pressed = []
        before = signal.signal(signal.SIGINT, lambda *_: pressed.append(True))
        try:
            self.repository = self.client.create(tangled_client.KNOT, self.name, is_private=True,
                                                 spindle=on_tangled.SPINDLE)
        finally:
            signal.signal(signal.SIGINT, before)
        if pressed:
            raise KeyboardInterrupt

    def read(self):
        found = self.client.repository_at(self.repository.did)
        expect(found.is_private, True, "whether its knot says that it is private")
        self.client.refresh_lease(self.repository)
        self.client.declare(self.repository)
        ends = time.monotonic() + SECONDS_TO_SHOW
        while True:
            try:
                listed = self.client.repository(self.client.session.did, self.name)
                break
            except NotFound:
                if time.monotonic() > ends:
                    raise
                time.sleep(2)
        expect(listed, found, "what the index has")

    def stay_unseen(self):
        with identity.acting_as_suede():
            try:
                tangled_client.Client(tangled_session.acting()).repository_at(self.repository.did)
            except NoAccess:
                return
        raise AssertionError("Suede was shown the private repository %s" % self.repository.did)

    def let_in(self):
        self.client.let_in(self.repository, self.suedes_did())
        with identity.acting_as_suede():
            tangled_client.Client(tangled_session.acting()).repository_at(self.repository.did)

    def suedes_did(self):
        return identity.account().did

    def git(self, *args):
        """A commit here is nobody's that needs a signature, and the project's own settings say whose it is."""
        return subprocess.run(["git", "-C", self.checkout, "-c", "commit.gpgsign=false", "-c", "user.name=Suede's live check",
                               "-c", "user.email=" + self.client.session.did] + list(args), check=True,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()

    def commit(self, name, text):
        path = os.path.join(self.checkout, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "Add " + name)

    def push_first(self):
        subprocess.run(["git", "init", "--quiet", "--initial-branch=main", self.checkout], check=True)
        self.git("remote", "add", "origin", "git@tangled.org:%s/%s" % (self.person, self.name))
        self.commit(".tangled/workflows/suede-ci.yml", WORKFLOW)
        git_access.run(["push", "origin", "main"], self.checkout)

    def open_issue(self):
        body = os.path.join(self.checkout, ".git", "issue.md")
        with open(body, "w") as handle:
            handle.write("Opened by Suede's live check.")
        with identity.acting_as_suede():
            self.issue = host.create_issue(self.checkout, "Suede's live check", body)
            expect([each.id for each in host.open_issues(self.checkout)], [self.issue.id], "the list of open issues")

    def open_pull_request(self):
        self.git("switch", "--quiet", "--create", "check")
        self.commit("check.txt", "x\n")
        with identity.acting_as_suede():
            git_access.run(["push", "origin", "check"], self.checkout)
            self.pull_request = host.open_pull_request(
                self.checkout, "Suede's live check", "Closes " + self.issue.shown, "check", "main", False)
        expect(self.pull_request.head, self.git("rev-parse", "HEAD"), "the pull request's commit")

    def wait_for_ci(self):
        ends = time.monotonic() + CI_SECONDS
        with identity.acting_as_suede():
            while True:
                found = host.checks(self.checkout, self.pull_request)
                if found and all(check.bucket != host.PENDING for check in found):
                    break
                if time.monotonic() > ends:
                    raise AssertionError("CI did not end in %d minutes" % (CI_SECONDS // 60))
                time.sleep(5)
        expect([check.bucket for check in found], [host.PASSED], "what CI says")

    def merge(self):
        with identity.acting_as_suede():
            host.merge(self.checkout, self.pull_request)
            expect(host.pull_request(self.checkout, self.pull_request.id).state, host.MERGED, "the pull request")
            expect(host.issue(self.checkout, self.issue.id).state, host.CLOSED, "the issue")

    def delete(self):
        """Asks for it by its name, which no other repository has, because the step that made it may have failed."""
        did = self.client.private_repository(self.name)
        if did:
            self.client.delete(self.client.repository_at(did))
        Remembering.forget_kept()

    def end_logins(self):
        for login in tangled_session.logins():
            tangled_session.Session(login.did).end()
        with identity.acting_as_suede():
            for login in tangled_session.logins():
                tangled_session.Session(login.did).end()


def expect(found, wanted, what):
    if found != wanted:
        raise AssertionError("%s is %s and not %s" % (what, found, wanted))


def main(words):
    if len(words) != 3:
        sys.exit(__doc__)
    if lib.in_claude_session() and not os.environ.get(tangled_client.STAND_IN):
        sys.exit("This signs in to real accounts and writes to Tangled, so it is for the owner to run, in their own "
                 "terminal.")
    # They would lead to logins that are in use, and have Suede act where the person does.
    for name in ("SUEDE_STATE_DIR", identity.SWITCH):
        os.environ.pop(name, None)
    lib.set_root("")
    # The guard, the sandbox and the `Read` rules keep Claude out of this folder and all that is in it. Those of Suede
    # 0.16.0, which this runs beside before the next release, do not know the folder of today's logins yet.
    os.makedirs(identity.login_folder(), 0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="live-check-", dir=identity.login_folder()) as folder:
        lib.set_root(folder)
        os.makedirs(lib.STATE_DIR)
        tangled.Client = tangled_client.Client = Remembering
        return Check(*map(tangled_login.checked_handle, words[:2]), key=os.path.abspath(words[2]), folder=folder).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
