"""A login of Suede's on Tangled that ends before a night does, or during one."""
import json
import os
import time
from unittest import mock

from suede import audit, cli, gate, identity, lib, night, tangled_session
from tests.tangled import ADA, SUEDE, WithTangled, commit, git, stand_in
from tests.test_night import OPTED_IN, SCORECARD

DAY = 86400
SIGN_IN = "`suede setup --tangled suede.example`"


class NightTest(WithTangled):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.base, "projects.json"), "w") as handle:
            json.dump({"pantry": self.repo}, handle)
        commit(self.repo, "suede.json", json.dumps(dict(OPTED_IN, project="pantry")))
        git(self.repo, "push", "-q", "origin", "main")
        os.chdir(self.repo)


class BeforeTest(NightTest):
    """The owner runs `suede night start` at the terminal."""

    def setUp(self):
        super().setUp()
        must = cli.must
        self.patch(mock.patch.object(cli, "must", side_effect=lambda command, cwd=None: "'AC Power'"
                                     if command[0] == "pmset" else must(command, cwd)))
        self.patch(mock.patch.object(cli, "start_keeper", side_effect=lambda tonight, place: place.close()))
        self.patch(mock.patch.object(cli, "start_night_session", return_value=None))

    def signed_in(self, days_ago):
        path = os.path.join(lib.STATE_DIR, identity.SESSIONS, identity.SUEDE, SUEDE + ".json")
        stand_in.save(path, dict(stand_in.load(path), signed_in=time.time() - days_ago * DAY))

    def test_a_login_that_lasts_beyond_the_night_lets_it_start(self):
        self.signed_in(days_ago=12)
        with self.as_ada():
            self.assertIn("the night is on until", self.suede("night", "start", "--until", "06:30"))

    def test_one_that_ends_before_the_night_does_or_has_ended_is_refused_with_the_command_to_run(self):
        self.signed_in(days_ago=13.9999)
        with self.as_ada():
            refusal = self.refused("night", "start", "--until", "06:30")
            self.assertRegex(refusal, r"no night started: Suede's login on Tangled ends about \w{3} .*, before the night "
                                      r"does\. Run %s" % SIGN_IN)
            self.ends_login()
            self.assertIn("Suede's login on Tangled has ended. Run " + SIGN_IN,
                          self.refused("night", "start", "--until", "06:30"))
        self.assertEqual(night.nights(), [])

    def test_a_project_on_tangled_that_nobody_set_up_does_not_hold_up_the_others(self):
        shed, cellar = os.path.join(self.base, "shed"), os.path.join(self.base, "cellar")
        for folder in (shed, cellar):
            git(self.base, "init", "-q", folder)
            git(folder, "remote", "add", "origin", "git@tangled.org:ada.example/" + os.path.basename(folder))
        with open(os.path.join(cellar, "suede.json"), "w") as contract:
            contract.write("{")
        with open(os.path.join(self.base, "projects.json"), "w") as projects:
            json.dump({"cellar": cellar, "pantry": self.repo, "shed": shed}, projects)
        with self.as_ada():
            self.assertIn("in pantry\n", self.suede("night", "start", "--until", "06:30"))

    def test_it_holds_up_no_night_without_a_project_on_tangled(self):
        self.ends_login()
        demo = os.path.join(self.base, "demo")
        git(self.base, "init", "-q", demo)
        git(demo, "remote", "add", "origin", "git@github.com:ada/demo.git")
        with open(os.path.join(demo, "suede.json"), "w") as contract, \
                open(os.path.join(self.base, "projects.json"), "w") as projects:
            json.dump(OPTED_IN, contract)
            json.dump({"demo": demo}, projects)
        with self.as_ada(), mock.patch.object(audit, "run"), \
                mock.patch.object(cli, "night_project_blockers", return_value={gate.ROUTINE: [], gate.STANDARD: []}):
            self.assertIn("in demo", self.suede("night", "start", "--until", "06:30"))


class DuringTest(NightTest):
    def test_work_stops_with_the_reason_and_the_morning_report_names_the_command(self):
        sort = self.everyone.files_issue(ADA, "Sort it", "Please.")
        now = int(time.time())
        night.begin(now + 8 * 3600, 10, ["pantry"], now)
        with open(os.path.join(self.base, "card.md"), "w") as handle:
            handle.write(SCORECARD)
        self.assertNotIn(SIGN_IN, self.suede("night", "report"))
        self.ends_login()
        with mock.patch.object(tangled_session, "sign_in", side_effect=AssertionError("a browser opened")):
            for command in (["issues", "--project", "pantry"], ["issues", sort, "--project", "pantry"]):
                self.assertIn("the login of @suede.example on Tangled has ended. The person runs " + SIGN_IN,
                              self.refused(*command))
        said = self.suede("night", "report")
        self.assertIn("Needs you: 1\n  Suede's login on Tangled has ended. Run " + SIGN_IN, said)
