"""The check that the owner runs against the real Tangled, run here against the stand-in."""
import contextlib
import glob
import io
import os
import re
import signal
import tempfile
import unittest
from unittest import mock

from suede import guard, identity, lib, tangled, tangled_client, tangled_session
from tests import live_tangled, services
from tests.tangled import ADA, STAND_IN, environment, send, stand_in, without_signatures


def interrupt():
    os.kill(os.getpid(), signal.SIGINT)


class LiveCheckTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = os.path.realpath(temp.name)
        self.folder = os.path.join(base, "tangled")
        self.browser = services.Browser(self.folder)
        self.state = os.path.join(base, "in-use")
        run, serve_forever = lib.run, tangled_session.Listener.serve_forever
        self.addCleanup(lib.set_root, "")
        for patcher in (mock.patch.dict(os.environ, {
                            **environment(base), tangled_client.STAND_IN: STAND_IN,
                            "SUEDE_STATE_DIR": self.state, identity.SWITCH: identity.SUEDE}),
                        # Not HOME, with which Apple's `git` takes ten times as long to start.
                        mock.patch.object(os.path, "expanduser",
                                          lambda path: path.replace("~", os.path.join(base, "home"))),
                        mock.patch.object(tangled_client, "send", self.send),
                        mock.patch.object(lib, "run", lambda command, **how: self.browser.open(command[1])
                                          if command[0] == "open" else run(command, **how)),
                        # Each sign-in would end with up to 50 ms in which its listener has not seen the order to stop.
                        mock.patch.object(tangled_session.Listener, "serve_forever",
                                          lambda listener, _interval: serve_forever(listener, 0.001)),
                        *without_signatures()):
            patcher.start()
            self.addCleanup(patcher.stop)
        # Ada has a repository and an attestation already.
        stand_in.Services(self.folder)
        self.mine = {ADA: {"org.tangled.graph.attestation/2222222222222": {"subject": "of something else"}}}
        stand_in.save(os.path.join(self.folder, "pocket.json"), self.mine)
        self.happens = {}
        for module in (tangled, tangled_client):
            self.addCleanup(setattr, module, "Client", module.Client)
        self.addCleanup(tangled.forget)

    def send(self, verb, url, headers, body=None):
        for part, does in list(self.happens.items()):
            if part in url + (body or b"").decode():
                does()
        return send(verb, url, headers, body)

    def run_check(self):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.code = live_tangled.main(["ada.example", "suede.example", "suede-key"])
        steps = re.findall(r"^(pass|FAIL)  (.*?)(?:: suede-live.*)?$", said.getvalue(), re.MULTILINE)
        self.said = said.getvalue()
        return steps

    def assert_nothing_is_left(self):
        kept = stand_in.load(os.path.join(self.folder, "pocket.json"))
        self.assertEqual({did: records for did, records in kept.items() if records}, self.mine)
        repositories = os.path.join(self.folder, "repositories")
        self.assertEqual(os.listdir(repositories) if os.path.isdir(repositories) else [], [])
        self.assertEqual([each["ended"] for each in services.oauth(self.folder)["sessions"]], [True, True])
        self.assertFalse(os.path.exists(self.state), "the logins in use have no part in it")

    def test_every_step_passes_and_nothing_is_left_or_told(self):
        steps = self.run_check()
        self.assertEqual((self.code, len(steps), {how for how, _ in steps}), (0, 13, {"pass"}), self.said)
        self.assert_nothing_is_left()
        for session in services.oauth(self.folder)["sessions"]:
            for secret in (session["access"], session["refresh"]):
                self.assertNotIn(secret, self.said)

    def test_claude_can_read_neither_login_while_it_runs(self):
        found = {}

        def look():
            found.update({who: glob.glob(os.path.join(lib.STATE_DIR, "tangled-logins", who, "did:*.json"))
                          for who in ("person", "suede")})
            raise tangled_client.NoAccess("both are signed in, which is enough here")
        self.happens = {"/xrpc/org.tangled.repo.createRepo": look}
        self.run_check()
        lib.set_root("")  # as in the session that would read them
        # What the managed settings name, also those of the release before the one that this is run for.
        denied = os.path.join(os.path.expanduser("~"), ".suede", "tangled")
        for who in ("person", "suede"):
            (login,) = found[who]
            self.assertTrue(login.startswith(denied + os.sep), login)
            self.assertIn("login on Tangled", guard.check_file_tool("Read", login))
        self.assertEqual(os.listdir(denied), [])

    def assert_cleaned_up_after(self, part, does, said):
        """`does` happens once, when a request that has `part` is made."""
        self.happens = {part: lambda: self.happens.clear() or does()}
        steps = self.run_check()
        self.assertEqual((self.code, steps[-2:]), (1, [("pass", "the repository and its attestations are gone"),
                                                       ("pass", "both logins ended")]), self.said)
        self.assertIn(said, self.said)
        self.assert_nothing_is_left()

    def test_after_a_failure_it_removes_what_it_made(self):
        def refuse():
            raise tangled_client.NoAccess("the pocket is closed")

        self.assert_cleaned_up_after('"state": "completed"', refuse, "the pocket is closed")

    def test_after_ctrl_c_it_removes_what_it_made(self):
        self.assert_cleaned_up_after("/xrpc/org.tangled.space.refreshLease", interrupt, "stopped with Ctrl-C")

    def test_after_ctrl_c_while_the_knot_makes_the_repository_it_is_removed_too(self):
        self.assert_cleaned_up_after("/xrpc/org.tangled.repo.createRepo", interrupt, "stopped with Ctrl-C")

    def test_claude_cannot_run_it_against_the_real_tangled(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", tangled_client.STAND_IN: ""}), \
                self.assertRaisesRegex(SystemExit, "for the owner to run"):
            live_tangled.main(["ada.example", "suede.example", "suede-key"])
        self.assertEqual((services.requests(self.folder), self.browser.opened), ([], []))


if __name__ == "__main__":
    unittest.main()
