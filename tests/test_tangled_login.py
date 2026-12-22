"""`suede login`, `suede setup --tangled`, and what `suede doctor` says of Tangled, on a scratch disk with the stand-ins for
Tangled."""
import importlib.machinery
import importlib.util
import os
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from suede import host_types, installation, lib, tangled, tangled_login, tangled_session
from tests import services
from tests.machine import ScratchMachine, read, write
from tests.tangled import ADA, AS_SUEDE, STAND_INS, SUEDE, environment, git, on_services, stand_in, without_signatures

REAL_RUN = tangled_login.run_program


def load_ssh():
    loader = importlib.machinery.SourceFileLoader("stand_in_ssh", os.path.join(STAND_INS, "ssh"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("stand_in_ssh", loader))
    loader.exec_module(module)
    return module


ssh = load_ssh()


def run_program(command):
    """What `tangled_login.run_program` does, with the stand-in for `ssh` in this process."""
    if command[0] != "ssh":
        return REAL_RUN(command)
    code, said = ssh.answer(command[1:], os.environ)
    return subprocess.CompletedProcess(command, code, said)


def contents(folder):
    """The text of each file in a folder, by its path."""
    return {os.path.join(where, name): read(where, name) for where, _, names in os.walk(folder) for name in names}


class OnTangled(ScratchMachine):
    """The account `suede.example` on Tangled has the key `suede-key`."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.keys = folder.name
        for name, passphrase in (("suede-key", ""), ("other-key", ""), ("locked-key", "a passphrase")):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-f", cls.key(name)], check=True)

    @classmethod
    def key(cls, name="suede-key"):
        return os.path.join(cls.keys, name)

    def setUp(self):
        super().setUp()
        env = environment(self.tmp)
        self.tangled = env["STAND_IN_TANGLED"]
        self.projects = os.path.join(self.tmp, "projects.json")
        self.browser = services.Browser(self.tangled)
        for patcher in (mock.patch.dict(os.environ, dict(env, SUEDE_PROJECTS=self.projects)),
                        mock.patch.object(tangled_login, "run_program", run_program), *on_services()):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(tangled.forget)
        stand_in.Services(self.tangled).make(ADA, "pantry")
        self.change_account(keys=[read(self.key() + ".pub")])

    def run_program(self, command, **options):
        if command[0] == "open":
            self.browser.open(command[1])
            return 0, ""
        return super().run_program(command, **options)

    def change_account(self, did=SUEDE, **facts):
        path = os.path.join(self.tangled, "accounts.json")
        accounts = stand_in.load(path)
        accounts[did].update(facts)
        stand_in.save(path, accounts)

    def sign_in(self, *more, handle="suede.example"):
        return self.suede("setup", "--no-backup", "--tangled", handle, *more)

    def log_in(self, handle="ada.example"):
        return self.suede("login", handle)

    def logins(self, who=None):
        """The handles that the person is signed in as, or with AS_SUEDE those of Suede."""
        with mock.patch.dict(os.environ, who or {}):
            return [login.handle for login in tangled_session.logins()]

    def record(self):
        return lib.read_json(os.path.join(lib.STATE_DIR, "tangled.json"))


class SignInTest(OnTangled):
    def test_the_first_setup_ends_signed_in_and_the_next_asks_for_the_browser_alone(self):
        said = self.sign_in("--key", self.key())
        self.assertEqual((self.code, self.steps), (0, ["lock", "install"]), said)
        self.assertIn("\u2713 Suede is signed in to Tangled as @suede.example\nNext: cd ", said)
        account = {"handle": "suede.example", "did": SUEDE, "key": self.key()}
        self.assertEqual((self.record(), self.logins(AS_SUEDE), self.doctor()), (account, ["suede.example"], []))

        said = self.sign_in()
        self.assertEqual((self.code, self.steps, self.record()), (0, [], account), said)
        self.assertEqual((self.logins(AS_SUEDE), len(self.browser.opened)), (["suede.example"], 2))

    def test_a_person_approves_in_the_browser_and_is_told_so_there_and_in_the_terminal(self):
        said = self.log_in("@ada.example")
        self.assertEqual((self.code, self.logins()), (0, ["ada.example"]), said)
        self.assertIn(self.browser.opened[0], said)
        self.assertIn("\u2713 You are signed in to Tangled as @ada.example\n", said)
        self.assertIn("Signed in to Tangled", self.browser.page())
        self.assertIn("go back to your terminal", self.browser.page())

    def test_neither_sign_in_makes_a_login_for_the_other(self):
        self.log_in()
        self.assertEqual((self.logins(), self.logins(AS_SUEDE)), (["ada.example"], []))
        self.sign_in("--key", self.key())
        self.assertEqual((self.logins(), self.logins(AS_SUEDE)), (["ada.example"], ["suede.example"]))

    def test_it_asks_for_no_say_over_the_account_itself(self):
        self.log_in()
        session, = services.oauth(self.tangled)["sessions"]
        self.assertNotIn("account:*?action=manage", session["scope"].split())
        self.assertIn("rpc:com.atproto.repo.createRecord?aud=*", session["scope"].split())

    def test_a_person_may_have_several_accounts_and_acts_as_the_newest(self):
        self.log_in()
        said = self.log_in("studio.example")
        self.assertEqual(self.logins(), ["studio.example", "ada.example"])
        self.assertIn("You act as @studio.example from now on. @ada.example stays signed in too.", said)
        self.log_in()
        self.assertEqual(self.logins(), ["ada.example", "studio.example"])

    def test_no_token_or_key_is_printed_or_left_where_another_user_of_the_mac_can_read_it(self):
        said = self.sign_in("--key", self.key()) + self.log_in() + self.browser.page()
        folder = os.path.join(lib.STATE_DIR, "tangled-logins")
        for where, _, names in os.walk(folder):
            for path in [where] + [os.path.join(where, name) for name in names]:
                self.assertEqual(os.stat(path).st_mode & 0o77, 0, path)
        secrets = [held[name] for held in services.oauth(self.tangled)["sessions"] for name in ("access", "refresh")]
        kept = "".join(contents(folder).values())
        elsewhere = said + "".join(text for path, text in contents(self.disk).items() if not path.startswith(folder))
        for secret in secrets + ["PRIVATE KEY"]:
            self.assertIn(secret, kept)
            self.assertNotIn(secret, elsewhere)

    def test_nothing_of_the_persons_changes(self):
        self.log_in()
        home = os.path.join(self.disk, "home")
        write(home, ".gitconfig", "[user]\n\tname = Ada\n")
        write(home, ".ssh/config", "Host tangled.org\n")
        write(home, ".ssh/known_hosts", "")
        write(home, ".local/state/tangled/accounts.json", "[]")
        git(home, "init", "-q", "pantry")
        git(os.path.join(home, "pantry"), "remote", "add", "origin", "git@tangled.org:ada.example/pantry")
        stand_in.save(self.projects, {"pantry": os.path.join(home, "pantry")})
        places = [os.path.join(home, name) for name in (".ssh", ".local", "pantry", ".suede/tangled-logins/person")]

        def theirs():
            return [contents(place) for place in places] + [read(home, ".gitconfig")]

        before = theirs()
        self.sign_in("--key", self.key())
        self.assertEqual((self.code, theirs()), (0, before))


class LoginThatStaysTest(OnTangled):
    """Suede and the person are signed in already, and a new sign-in does not come about."""

    def setUp(self):
        super().setUp()
        for patcher in without_signatures():
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sign_in("--key", self.key())
        self.log_in()
        self.before = contents(lib.STATE_DIR)

    def assert_as_before(self, does, said, on_the_page=None):
        self.browser.does = does
        for run, kept in ((self.log_in, "You are still signed in as before."),
                          (self.sign_in, "Suede's login on Tangled is as it was.")):
            shown = run()
            self.assertEqual((self.code, contents(lib.STATE_DIR)), (1, self.before), shown)
            self.assertIn(said, shown)
            self.assertTrue(shown.endswith(kept + "\n"), shown)
            if on_the_page:
                self.assertIn("Not signed in to Tangled", self.browser.page())
                self.assertIn(on_the_page, self.browser.page())

    def test_after_deny(self):
        self.assert_as_before("deny", "it was denied in the browser", "It was denied in the browser.")

    def test_after_a_closed_tab(self):
        with mock.patch.object(tangled_session, "APPROVAL_SECONDS", 0.01):
            self.assert_as_before("close", "nobody approved it in the browser")

    def test_after_ctrl_c(self):
        self.assert_as_before("cancel", "suede: cancelled. ")

    def test_after_approving_as_another_account(self):
        self.browser.does = "studio.example"
        for run, wanted in ((self.log_in, "ada"), (self.sign_in, "suede")):
            shown, why = run(), "t was approved as @studio.example, and not as @%s.example" % wanted
            self.assertEqual((self.code, contents(lib.STATE_DIR)), (1, self.before), shown)
            self.assertIn(why, shown)
            self.assertIn(why, self.browser.page())
            self.assertTrue(services.oauth(self.tangled)["sessions"][-1]["ended"], "the server still has that login")

    def test_when_the_network_goes_while_the_page_is_open(self):
        visits = self.browser.visit

        def unplug_and_visit(address):
            write(self.tangled, "offline", "")
            visits(address)

        with mock.patch.object(self.browser, "visit", unplug_and_visit):
            self.assertIn("Tangled could not be reached", self.log_in())
        self.assertEqual((self.code, contents(lib.STATE_DIR)), (1, self.before))

    def test_when_the_disk_is_full_before_another_account_is_noted(self):
        self.change_account(ADA, keys=[read(self.key() + ".pub")])
        with mock.patch.object(lib, "replace_file", side_effect=OSError("No space left on device")), \
                self.assertRaises(OSError):
            self.sign_in(handle="ada.example")
        self.assertEqual(contents(lib.STATE_DIR), self.before)

    def test_a_sign_in_that_only_another_page_calls_back_goes_on_waiting(self):
        """What calls lacks the word that only the sign-in page was given."""
        opens = self.browser.open

        def open_after_a_stranger(address):
            waiting = services.oauth(self.tangled)["waiting"]
            with self.assertRaises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(list(waiting.values())[-1]["redirect_uri"] + "?code=x&state=guess", timeout=5)
            refused.exception.close()
            opens(address)

        with mock.patch.object(self.browser, "open", open_after_a_stranger):
            self.assertIn("\u2713 You are signed in", self.log_in())

    def takes_another_account(self):
        """Suede acts as `ada.example` from now on. Returns what was said, and whether the server ended the earlier login."""
        self.change_account(ADA, keys=[read(self.key() + ".pub")])
        said = self.sign_in(handle="ada.example")
        self.assertEqual((self.code, self.record()["did"], self.logins(AS_SUEDE)), (0, ADA, ["ada.example"]), said)
        return said, services.oauth(self.tangled)["sessions"][0]["ended"]

    def test_the_login_of_the_account_that_suede_had_before_ends_here_and_at_the_server(self):
        said, ended = self.takes_another_account()
        self.assertTrue(ended)
        self.assertNotIn("could not be ended", said)

    def test_when_the_server_does_not_end_the_earlier_login_it_says_how_long_that_lasts(self):
        with mock.patch.object(tangled_session, "_revoke", side_effect=host_types.Offline("pds.example did not answer")):
            said, ended = self.takes_another_account()
        self.assertFalse(ended)
        self.assertRegex(said, r"The earlier login of @suede\.example could not be ended at its server: pds\.example did not "
                               r"answer\. It is gone from this Mac, and ends there about \w{3} \d\d \w{3} at ")

    def test_an_earlier_login_that_had_ended_already_is_no_trouble(self):
        path = os.path.join(lib.STATE_DIR, "tangled-logins", "suede", SUEDE + ".json")
        held = stand_in.load(path)
        del held["tokens"]
        stand_in.save(path, held)
        said, _ = self.takes_another_account()
        self.assertNotIn("could not be ended", said)


class RefusedTest(OnTangled):
    def assert_refused(self, *said, flags=None, handle="suede.example"):
        before = self.files_on_disk()
        shown = self.sign_in(*(flags or ("--key", self.key())), handle=handle)
        for part in said + ("Nothing was changed",):
            self.assertIn(part, shown)
        self.assertEqual((self.code, self.steps, self.files_on_disk()), (1, [], before))
        self.assertEqual(self.browser.opened, [])

    def test_a_key_that_the_host_does_not_know_as_the_accounts(self):
        other = self.key("other-key")
        self.change_account(ADA, keys=[read(other + ".pub")])
        self.assert_refused("does not know the key %s as one of @suede.example's" % other,
                            "https://tangled.org/settings/keys/new", " ".join(read(other + ".pub").split()[:2]),
                            flags=("--key", other))

    def test_a_key_that_cannot_be_used(self):
        for name in ("locked-key", "no-such-key"):
            self.assert_refused("cannot use the key " + self.key(name), "without a passphrase",
                                flags=("--key", self.key(name)))

    def test_when_the_host_does_not_know_the_handle_or_cannot_be_reached(self):
        self.assert_refused("Check the handle", "Hi there!", handle="nobody.example")
        write(self.tangled, "offline", "")
        self.assert_refused("your network", "Could not resolve hostname")

    def test_words_that_are_missing_or_wrong(self):
        self.assert_refused("suede setup --tangled suede.example --key <path>", flags=("--no-backup",))
        self.assert_refused("is not a handle on Tangled", handle="suede")
        before = self.files_on_disk()
        self.assertIn("`--tangled <handle>` names", self.set_up("--no-backup", "--key", self.key()))
        self.assertEqual((self.code, self.files_on_disk()), (1, before))

    def test_a_person_who_names_no_account_that_there_is(self):
        before = self.files_on_disk()
        for handle, said in (("ada", "is not a handle on Tangled"),
                             ("nobody.example", "there is no account @nobody.example. Nothing was stored.")):
            self.assertIn(said, self.log_in(handle))
            self.assertEqual((self.code, self.browser.opened, self.files_on_disk()), (1, [], before))

    def test_from_claude(self):
        with mock.patch.dict(os.environ, AS_SUEDE):
            self.assert_refused("in their own terminal")
            self.assertIn("`suede login ada.example` in their own terminal", self.log_in())
        self.assertEqual((self.code, self.browser.opened), (1, []))


class DoctorTest(OnTangled):
    def setUp(self):
        super().setUp()
        self.set_up()
        for patcher in without_signatures():
            patcher.start()
            self.addCleanup(patcher.stop)

    def says(self):
        """Each of its lines about Tangled: the state, the login, and what clears it."""
        tangled.forget()
        with self.running_from(self.lock):
            return [tuple(check) for check in installation.doctor_checks() if "signed in to Tangled" in check.label]

    def assert_each_says_what_clears_it(self, state):
        suede, person = "Suede signed in to Tangled", "you signed in to Tangled"
        self.assertEqual(self.says(), [(state, suede, "run `suede setup --tangled <handle> --key <path>`"),
                                       (state, person, "run `suede login <handle>`")])
        self.sign_in("--key", self.key())
        for handle in ("ada.example", "studio.example"):
            self.log_in(handle)
        found, expected = self.says(), time.strftime("until about %a %d %b at ", time.localtime(time.time() + 14 * 86400))
        self.assertEqual([(each[0], each[2]) for each in found], [("ok", "")] * 3)
        for (_, label, _), start in zip(found, (suede + " as @suede.example, ", person + " as @studio.example, ",
                                                person + " as @ada.example, ")):
            self.assertTrue(label.startswith(start + expected), label)
        for handle in ("suede.example", "studio.example"):
            stand_in.change_sessions(self.tangled, handle, ends=0, ended=True)
        ended = [(state, suede + " as @suede.example", "the login has ended; run `suede setup --tangled suede.example`"),
                 (state, person + " as @studio.example", "the login has ended; run `suede login studio.example`")]
        self.assertEqual(self.says(), ended + found[2:])
        write(self.tangled, "offline", "")
        away = "Tangled could not be reached: pds.example did not answer, so whether the login holds is not known"
        self.assertEqual(self.says(), ended + [(state, person + " as @ada.example", away)])

    def test_without_a_project_on_tangled_it_only_notes(self):
        stand_in.save(self.projects, {"gone": os.path.join(self.tmp, "gone")})
        self.assert_each_says_what_clears_it("note")

    def test_with_a_project_on_tangled_it_fails(self):
        pantry = os.path.join(self.tmp, "pantry")
        git(self.tmp, "init", "-q", pantry)
        git(pantry, "remote", "add", "origin", "git@tangled.org:ada.example/pantry")
        stand_in.save(self.projects, {"pantry": pantry})
        self.assert_each_says_what_clears_it("FAIL")

    def test_a_login_that_the_tangled_program_made_is_left_alone_and_the_command_for_a_new_one_is_named(self):
        write(lib.STATE_DIR, "tangled.json", lib.json_text({"handle": "suede.example", "did": SUEDE, "key": self.key()}))
        write(lib.STATE_DIR, "tangled/accounts.json", "[]")
        self.assertEqual(self.says()[0], ("note", "Suede signed in to Tangled", "run `suede setup --tangled suede.example`"))
        self.sign_in()
        self.assertEqual((self.code, read(lib.STATE_DIR, "tangled/accounts.json")), (0, "[]"))


if __name__ == "__main__":
    unittest.main()
