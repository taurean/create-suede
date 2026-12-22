"""`suede setup --tangled`, and what `suede doctor` says of Tangled, on a scratch disk with the stand-ins for Tangled."""
import importlib.machinery
import importlib.util
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import installation, lib, tangled, tangled_login
from tests.machine import ScratchMachine, read, write
from tests.tangled import ADA, AS_SUEDE, PASSWORD, STAND_IN, SUEDE, environment, git, stand_in, start

BREW = "`brew tap tangled/tap https://tangled.org/tangled.org/homebrew-tap && brew install tangled/tap/tangled`"
ANOTHER = "another-sesame"
REAL_RUN = tangled_login.run_program


def load_ssh():
    loader = importlib.machinery.SourceFileLoader("stand_in_ssh", os.path.join(os.path.dirname(STAND_IN), "ssh"))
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
        self.login = os.path.join(lib.STATE_DIR, "tangled")
        self.prompt = mock.Mock(return_value=PASSWORD)
        for patcher in (mock.patch.dict(os.environ, dict(env, SUEDE_PROJECTS=self.projects)),
                        mock.patch.object(tangled, "start", start),
                        mock.patch.object(tangled_login, "run_program", run_program),
                        mock.patch("getpass.getpass", self.prompt),
                        mock.patch("sys.stdin", mock.Mock(isatty=lambda: True))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(tangled.forget)
        stand_in.answer(["auth", "login", "ada.example", "--password", PASSWORD], env)
        self.change_account(keys=[read(self.key() + ".pub")])

    def change_account(self, did=SUEDE, **facts):
        path = os.path.join(self.tangled, "accounts.json")
        accounts = stand_in.load(path)
        accounts[did].update(facts)
        stand_in.save(path, accounts)

    def sign_in(self, *more, handle="suede.example"):
        return self.suede("setup", "--no-backup", "--tangled", handle, *more)

    def logins(self):
        return [(login["did"], login["status"]) for login in stand_in.load(os.path.join(self.login, "accounts.json"))]

    def record(self):
        return lib.read_json(os.path.join(lib.STATE_DIR, "tangled.json"))


class SignInTest(OnTangled):
    def test_the_first_setup_ends_signed_in_and_the_next_takes_another_password_alone(self):
        said = self.sign_in("--key", self.key())
        self.assertEqual((self.code, self.steps), (0, ["lock", "install"]), said)
        self.assertIn("\u2713 Suede is signed in to Tangled as @suede.example\nNext: cd ", said)
        account = {"handle": "suede.example", "did": SUEDE, "key": self.key()}
        self.assertEqual((self.record(), self.logins(), self.doctor()), (account, [(SUEDE, "valid")], []))

        self.change_account(password=ANOTHER)
        self.prompt.return_value = ANOTHER
        said += self.sign_in()
        self.assertEqual((self.code, self.steps, self.record()), (0, [], account), said)
        self.assertEqual((self.logins(), self.prompt.call_count), ([(SUEDE, "valid")], 2))
        self.assertEqual(sorted(name for name in os.listdir(lib.STATE_DIR) if name.startswith("tangled")),
                         ["tangled", "tangled.json"])
        written = said + read(self.tangled, "calls").split("\n", 1)[1] + "".join(contents(self.disk).values())
        for password in (PASSWORD, ANOTHER):
            self.assertNotIn(password, written)

    def test_nothing_of_the_persons_changes(self):
        home = os.path.join(self.disk, "home")
        write(home, ".gitconfig", "[user]\n\tname = Ada\n")
        write(home, ".ssh/config", "Host tangled.org\n")
        write(home, ".ssh/known_hosts", "")
        write(home, ".local/state/tangled/accounts.json", "[]")
        git(home, "init", "-q", "pantry")
        git(os.path.join(home, "pantry"), "remote", "add", "origin", "git@tangled.org:ada.example/pantry")
        stand_in.save(self.projects, {"pantry": os.path.join(home, "pantry")})
        places = [os.path.join(home, name) for name in (".ssh", ".local", "pantry")] + [
            os.path.join(self.tangled, "login")]

        def theirs():
            return [contents(place) for place in places] + [read(home, ".gitconfig")]

        before = theirs()
        self.sign_in("--key", self.key())
        self.assertEqual((self.code, theirs()), (0, before))


class LoginThatStaysTest(OnTangled):
    """Suede is signed in already, and the person makes a new login that does not come about."""

    def setUp(self):
        super().setUp()
        self.sign_in("--key", self.key())
        self.before = contents(lib.STATE_DIR)

    def assert_as_before(self, *said):
        shown = self.sign_in()
        for part in said:
            self.assertIn(part, shown)
        self.assertEqual((self.code, contents(lib.STATE_DIR)), (1, self.before))

    def test_after_a_wrong_password_an_empty_one_and_ctrl_c_at_the_prompt(self):
        for typed, said in (("wrong", "the login refused a password session"), ("", "no password was typed"),
                            (KeyboardInterrupt(), "cancelled"), (EOFError(), "cancelled")):
            self.prompt.side_effect = [typed]
            self.assert_as_before(said, "Suede's login on Tangled is as it was.")

    def test_after_ctrl_c_while_tangled_is_asked_and_when_it_does_not_answer(self):
        for happens, said in ((KeyboardInterrupt(), "cancelled"),
                              (subprocess.TimeoutExpired("tangled", 60), "Tangled could not be reached")):
            with mock.patch.object(tangled, "start", side_effect=happens):
                self.assert_as_before(said)

    def test_when_the_account_wants_a_second_factor_it_shows_what_tangled_says(self):
        asked = "Error: a sign in code is needed\nHint: pass the code with --auth-factor\n"
        with mock.patch.object(tangled, "start", return_value=subprocess.CompletedProcess([], 1, "", asked)):
            self.assert_as_before(asked.strip())

    def test_when_the_disk_is_full_before_another_account_is_noted(self):
        self.change_account(ADA, keys=[read(self.key() + ".pub")])
        with mock.patch.object(lib, "replace_file", side_effect=OSError("No space left on device")), \
                self.assertRaises(OSError):
            self.sign_in(handle="ada.example")
        self.assertEqual(contents(lib.STATE_DIR), self.before)

    def test_what_a_killed_run_left_is_gone_after_the_next(self):
        write(self.login + ".new", "accounts.json", "[{")
        self.sign_in()
        self.assertEqual((self.code, self.logins(), os.path.exists(self.login + ".new")),
                         (0, [(SUEDE, "valid")], False))


class RefusedTest(OnTangled):
    def assert_refused(self, *said, flags=None, handle="suede.example"):
        before = self.files_on_disk()
        shown = self.sign_in(*(flags or ("--key", self.key())), handle=handle)
        for part in said + ("Nothing was changed",):
            self.assertIn(part, shown)
        self.assertEqual((self.code, self.steps, self.files_on_disk()), (1, [], before))
        self.prompt.assert_not_called()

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

    def test_without_a_terminal_without_tangled_and_from_claude(self):
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: False)):
            self.assert_refused("there is no terminal to ask in")
        self.missing = {"tangled"}
        self.assert_refused("`tangled` is not installed", BREW)
        self.missing = set()
        with mock.patch.dict(os.environ, AS_SUEDE):
            self.assert_refused("in their own terminal")


class DoctorTest(OnTangled):
    def setUp(self):
        super().setUp()
        self.set_up()

    def assert_says(self, *expected):
        """What it says of Tangled: the state, and what clears it."""
        tangled.forget()
        with self.running_from(self.lock):
            found = {check.label: (check.state, check.advice) for check in installation.doctor_checks()}
        self.assertEqual((found["tangled installed"], found["Suede signed in to Tangled"]), expected)

    def assert_each_says_what_clears_it(self, state):
        installed = ("ok", "")
        self.missing = {"tangled"}
        self.assert_says((state, "run " + BREW), (state, "not known without `tangled`"))
        self.missing = set()
        self.assert_says(installed, (state, "run `suede setup --tangled <handle> --key <path>`"))
        self.sign_in("--key", self.key())
        self.assert_says(installed, ("ok", ""))
        logins = os.path.join(self.login, "accounts.json")
        stand_in.save(logins, [dict(login, status="expired") for login in stand_in.load(logins)])
        self.assert_says(installed, (state, "the login of @suede.example has ended; run `suede setup --tangled "
                                            "suede.example`"))
        write(self.tangled, "offline", "")
        self.assert_says(installed, (state, "Tangled could not be reached, so whether Suede is signed in is not known"))

    def test_without_a_project_on_tangled_it_only_notes(self):
        stand_in.save(self.projects, {"gone": os.path.join(self.tmp, "gone")})
        self.assert_each_says_what_clears_it("note")

    def test_with_a_project_on_tangled_it_fails(self):
        pantry = os.path.join(self.tmp, "pantry")
        git(self.tmp, "init", "-q", pantry)
        git(pantry, "remote", "add", "origin", "git@tangled.org:ada.example/pantry")
        stand_in.save(self.projects, {"pantry": pantry})
        self.assert_each_says_what_clears_it("FAIL")


if __name__ == "__main__":
    unittest.main()
