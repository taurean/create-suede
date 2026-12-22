#!/usr/bin/env python3
"""Checks Suede's client against the real Tangled, for the owner to run once before a release that changes it.

  python3 tests/live_tangled.py <your handle> <Suede's handle>

Both accounts are asked for in the browser. It makes a private repository for you, opens and closes an issue in it, and
deletes it again. It has a folder of its own for the logins, so it neither uses nor changes the ones of this Mac, and it
ends them. Clean-up takes only what it made, also after a failure or Ctrl-C.

With SUEDE_STAND_IN_FOR_TANGLED set to tests/stand-ins/tangled-services, it runs against that instead.
"""
import os
import secrets
import signal
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugin", "scripts"))
from suede import identity, lib, tangled_client, tangled_login, tangled_session  # noqa: E402
from suede.host_types import Failure, NoAccess, NotFound  # noqa: E402

KNOT, KNOT_OF_THE_STAND_IN = "knot1.tangled.sh", "knot.example"
SECONDS_TO_SHOW = 30


class Remembering(tangled_client.Client):
    """Knows which records it put beside the repository, which outlive that."""

    def __init__(self, session):
        super().__init__(session)
        self.kept = []

    def _pocket(self, verb, what, params=None, body=None):
        if what == "putRecord" and body["collection"] != tangled_client.DECLARATION:
            self.kept.append({name: body[name] for name in ("collection", "rkey")})
        return super()._pocket(verb, what, params, body)

    def forget_kept(self):
        for record in self.kept:
            try:
                self._pocket("POST", "deleteRecord", body=record)
            except NotFound:
                pass


class Check:
    def __init__(self, person, suede):
        self.person, self.suede = person, suede
        self.name = "suede-live-check-" + secrets.token_hex(4)
        self.knot = KNOT_OF_THE_STAND_IN if tangled_client.stand_in() else KNOT
        self.client = None
        self.failed = False

    def step(self, what, does):
        """Prints how it went, and returns whether what comes next can be tried."""
        try:
            does()
        except (Failure, AssertionError, SystemExit, OSError) as failure:
            self.failed = True
            print("FAIL  %s\n      %s" % (what, str(failure).replace("\n", "\n      ")), flush=True)
            return False
        print("pass  " + what, flush=True)
        return True

    def run(self):
        steps = (("you signed in as @%s" % self.person, self.sign_in_person),
                 ("Suede signed in as @%s" % self.suede, self.sign_in_suede),
                 ("a private repository was made on %s: %s" % (self.knot, self.name), self.make),
                 ("its knot and the index show it to you", self.read),
                 ("Suede, which was not let in, cannot see it", self.stay_unseen),
                 ("an issue was opened, with its attestation", self.open_issue),
                 ("the issue was closed, with its attestation", self.close_issue))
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
                {"handle": self.suede, "did": held["did"], "key": ""}))

        with identity.acting_as_suede():
            tangled_login.in_browser(self.suede, keep, "The check ends here.")
            tangled_session.acting()

    def make(self):
        """Ctrl-C waits until it is known what the knot made."""
        pressed = []
        before = signal.signal(signal.SIGINT, lambda *_: pressed.append(True))
        try:
            self.repository = self.client.create_private(self.knot, self.name)
        finally:
            signal.signal(signal.SIGINT, before)
        if pressed:
            raise KeyboardInterrupt

    def read(self):
        found = self.client.repository_at(self.repository.did)
        expect(found.is_private, True, "whether its knot says that it is private")
        self.client.refresh_lease(self.repository)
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

    def open_issue(self):
        self.issue = self.client.add(self.repository, tangled_client.TICKET, {
            "$type": tangled_client.TICKET, "state": "open", "createdAt": tangled_client.timestamp(),
            "title": {"$type": "org.tangled.markup.markdown#inline", "text": "Suede's live check"}})
        expect(self.state(), "open", "the issue's state")

    def close_issue(self):
        self.client.change(self.repository, self.issue.uri, lambda issue: dict(issue, state="closed"))
        expect(self.state(), "closed", "the issue's state")

    def state(self):
        return self.client.record(self.repository.knot, self.issue.uri)["value"]["state"]

    def delete(self):
        """Asks for it by its name, which no other repository has, because the step that made it may have failed."""
        did = self.client.private_repository(self.name)
        if did:
            self.client.delete(self.client.repository_at(did))
        self.client.forget_kept()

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
    if len(words) != 2:
        sys.exit(__doc__)
    if lib.in_claude_session() and not os.environ.get(tangled_client.STAND_IN):
        sys.exit("This signs in to real accounts and writes to Tangled, so it is for the owner to run, in their own "
                 "terminal.")
    with tempfile.TemporaryDirectory(prefix="suede-live-check-") as folder:
        # They would lead to logins that are in use, and have Suede act where the person does.
        for name in ("SUEDE_STATE_DIR", identity.SWITCH):
            os.environ.pop(name, None)
        lib.set_root(folder)
        os.makedirs(lib.STATE_DIR)
        return Check(*(tangled_login.checked_handle(word) for word in words)).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
