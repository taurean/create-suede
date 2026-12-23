import json
import os
import unittest
from unittest import mock

from suede import gate, github, host, lib, project_settings, versions
from tests.mac import Mac, add_task, commit, git


class ListTest(Mac):
    def listed(self, *args):
        said, code = self.suede("list", "--json", *args)
        self.assertEqual(code, 0, said)
        return json.loads(said)

    def states(self):
        """The state of each of pantry's tasks, by its label."""
        return {task["label"]: task["state"] for project in self.listed()["projects"] for task in project["tasks"]}

    def test_each_project_has_a_line_and_a_broken_one_says_why(self):
        alone = os.path.join(self.home, "Developer", "lantern")
        git(self.base, "init", "-q", alone)
        self.register(gone=os.path.join(self.home, "Developer", "gone"), lantern=alone)
        said, code = self.suede("list")
        self.assertEqual((said.splitlines(), code), ([
            "gone     its folder is gone: ~/Developer/gone. If it moved, run `suede add` in its new place",
            "lantern  never released  no GitHub or Tangled remote, 0 in progress",
            "pantry   1.0.0 (semver)  1 open issue, 1 in progress"], 0))

    def test_without_github_it_prints_what_this_mac_knows(self):
        self.github.goes_offline()
        self.assertEqual(self.suede("ls"), (
            "pantry  1.0.0 (semver)  1 in progress\n\n"
            "GitHub could not be reached, so this is what this Mac knows.\n", 0))

    def test_one_project_that_github_will_not_show_leaves_the_others_as_they_are(self):
        with mock.patch.object(github, "run_gh", side_effect=host.NoAccess("no access to pantry")):
            self.assertIn("no access to pantry, 1 in progress", self.suede("list")[0])

    def test_a_task_is_merged_only_when_its_last_commit_was(self):
        """By squash, so git alone cannot tell."""
        self.assertEqual(self.states(), {"recipe-search": "in progress"})
        self.merge_on_github(self.open_pr())
        self.assertEqual(self.states(), {"recipe-search": "merged"})
        self.github.goes_offline()
        task, = self.listed()["projects"][0]["tasks"]
        self.assertEqual((task["state"], task["merged"]), ("in progress", None))
        self.github.comes_back()
        commit(self.task, "One more")
        self.assertEqual(self.states(), {"recipe-search": "in progress"})

    def test_a_pr_merged_into_another_branch_does_not_count(self):
        git(self.pantry, "push", "-q", "origin", "main:refs/heads/next")
        self.merge_on_github(self.open_pr(baseRefName="next"))
        self.assertEqual(self.states(), {"recipe-search": "in progress"})

    def test_a_task_without_a_commit_yet_is_not_merged(self):
        add_task(self.pantry, "43-shopping-lists", 43)
        self.assertEqual(self.states()["shopping-lists"], "in progress")

    def test_a_workers_task_says_whether_claude_is_on_it_stopped_or_is_done(self):
        self.record()
        self.assertEqual(self.states(), {"recipe-search": "Claude is on it"})
        self.record(status="ended")
        self.assertEqual(self.states(), {"recipe-search": "Claude stopped"})
        self.record(status="pr_open")
        number = self.open_pr(body="Tier: R1\n")
        self.assertEqual(self.states(), {"recipe-search": "in progress"})
        with self.on_github() as pantry:
            pantry["prs"][str(number)]["comments"] = [
                {"body": gate.REVIEW_MARKER % ("pass", git(self.task, "rev-parse", "HEAD"))}]
        self.assertEqual(self.states(), {"recipe-search": "ready to merge"})

    def test_your_own_pull_request_is_ready_when_its_checks_are_green(self):
        self.open_pr()
        self.assertEqual(self.states(), {"recipe-search": "ready to merge"})
        with self.on_github() as pantry:
            pantry["checks"] = "FAILURE"
        self.assertEqual(self.states(), {"recipe-search": "checks failing"})

    def test_reviewers_and_testers_worktrees_are_no_tasks(self):
        add_task(self.pantry, "review-42-recipe-search")
        self.assertEqual(list(self.states()), ["recipe-search"])

    def test_what_merged_since_the_newest_tag_is_not_out_yet_where_the_project_can_publish(self):
        def told():
            pantry, = self.listed("--local")["projects"]
            return pantry["version"], pantry["unpublished"]
        commit(self.pantry, "Sort by date")
        git(self.pantry, "push", "-q", "origin", "main")
        self.assertEqual(told(), ("1.0.0", None))
        commit(self.pantry, "Say how to publish", **{"suede.json": '{"commands": {"publish": "./out"}}'})
        git(self.pantry, "push", "-q", "origin", "main")
        self.assertEqual(told(), ("1.0.0", {"changes": 2, "unfinished": None}))
        git(self.pantry, "tag", "1.1.0")
        self.assertEqual(told(), ("1.1.0", {"changes": 0, "unfinished": "1.1.0"}))
        project_settings.set_published("pantry", self.pantry, "1.1.0")
        self.assertEqual(told(), ("1.1.0", None))

    def test_the_project_in_this_folder_is_known_though_it_is_not_on_the_list(self):
        os.remove(os.path.join(lib.AT_HOME, "projects.json"))
        self.assertIn("No projects yet", self.suede("list")[0])
        os.chdir(self.task)
        self.assertEqual(self.listed()["here"], {"project": "pantry", "task": "42-recipe-search"})


class SchemeTest(unittest.TestCase):
    def test_what_the_project_recorded_wins_and_a_version_like_neither_leaves_it_to_a_question(self):
        self.assertEqual([versions.scheme("2.1.0", "chronver"), versions.scheme("2026.12.21", None),
                          versions.scheme("2.1.0", None), versions.scheme("next", None), versions.scheme(None, None)],
                         ["chronver", "chronver", "semver", None, None])


class IssueTest(Mac):
    def test_a_claude_session_may_file_one_but_not_from_a_task_or_where_others_see_it(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertIn("\u2713 Filed pantry issue #43: Fix the search box", self.suede(
                "issue", "pantry", "Fix the search box")[0])
            with self.on_github() as pantry:
                pantry["permission"] = "READ"
            for flags in ([], ["--visible-to-others"]):
                said, code = self.suede("issue", "pantry", "Another", *flags)
                self.assertEqual(code, 1, said)
            os.chdir(self.task)
            self.assertEqual(self.suede("issue", "pantry", "Another")[1], 1)
        with self.on_github() as pantry:
            self.assertEqual(sorted(pantry["issues"]), ["42", "43"])


if __name__ == "__main__":
    unittest.main()
