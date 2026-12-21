import filecmp
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import checks, gate, verify

ROOT = os.path.join(os.path.dirname(__file__), "..")

GOOD_BODY = """## What
Adds retry to the upload client so a dropped connection no longer loses the file.

## Ask
Merge? CI is green and the review passed.

## Verified
42 passed, 0 failed. Build ok.

<details><summary>Agent context</summary>

Chose exponential backoff over a fixed delay because the API rate-limits bursts.

</details>
"""


RECORDED = gate.Recorded("docs", gate.ROUTINE, False)


def pr(**overrides):
    base = {"state": "OPEN", "isDraft": False, "baseRefName": "main", "headRefOid": "abc123",
            "body": GOOD_BODY + "\n<!-- suede: tier=R2 task=docs -->"}
    base.update(overrides)
    return base


PASS = gate.REVIEW_MARKER % ("pass", "abc123")
FAIL = gate.REVIEW_MARKER % ("fail", "abc123")


def review(comments):
    return gate.standing(gate.results(gate.VERDICT_MARKER, comments), "abc123", [])


def hands_on(comments):
    return gate.standing(gate.results(gate.TEST_RESULT_MARKER, comments), "abc123", [])


class PrBodyTest(unittest.TestCase):
    def test_well_formed_body_passes(self):
        self.assertEqual(checks.lint_pr_body(GOOD_BODY), [])

    def test_unfilled_template_fails(self):
        template = "## What\n<!-- hint -->\n## Ask\n<!-- hint -->\n## Verified\n<!-- hint -->\n"
        self.assertEqual(len(checks.lint_pr_body(template)), 3)

    def test_missing_or_extra_sections_fail(self):
        self.assertTrue(checks.lint_pr_body("## What\nx\n## Verified\ny\n"))
        self.assertTrue(checks.lint_pr_body(GOOD_BODY.replace("## Ask", "## Background\nlong story\n\n## Ask")))
        self.assertTrue(checks.lint_pr_body("Just fixed the thing."))

    def test_long_visible_text_fails_but_collapsed_detail_is_free(self):
        long_visible = GOOD_BODY.replace("42 passed, 0 failed. Build ok.", "\n".join("line %d" % n for n in range(30)))
        self.assertTrue(checks.lint_pr_body(long_visible))
        long_hidden = GOOD_BODY.replace("Chose exponential", "\n".join("note %d" % n for n in range(200)) + "\nChose")
        self.assertEqual(checks.lint_pr_body(long_hidden), [])

    def test_collapsed_block_must_be_labelled_for_agents(self):
        self.assertTrue(checks.lint_pr_body(GOOD_BODY.replace("Agent context", "More")))

    def test_comment_length_limit(self):
        self.assertEqual(checks.lint_comment_body("**Pass**: does what the brief asks."), [])
        self.assertTrue(checks.lint_comment_body("\n".join("finding %d" % n for n in range(13))))


class VendoredCopyTest(unittest.TestCase):
    def test_vendored_checks_match_the_source(self):
        self.assertTrue(filecmp.cmp(os.path.join(ROOT, ".suede", "checks.py"),
                                    os.path.join(ROOT, "plugin", "scripts", "suede", "checks.py"), shallow=False))


class MarkerTest(unittest.TestCase):
    def test_stub_and_hack_markers_are_found(self):
        lines = ["x = 1  # TODO: handle errors", "// FIXME later", "/* HACK: works around the parser */", "ok()"]
        self.assertEqual(len(checks.find_markers(lines)), 3)

    def test_ordinary_words_are_not_markers(self):
        self.assertEqual(checks.find_markers(["todoList.add(item)", "const hackathon = true", "class TodoItem:"]), [])


class NewProjectMarkerTest(unittest.TestCase):
    """A project right after `suede init`, with an empty `marker_ignore`, on a task branch."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.git("init", "--quiet", "--initial-branch=main")
        with open(os.path.join(self.root, "suede.json"), "w") as handle:
            json.dump({"project": "demo", "marker_ignore": []}, handle)
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "first")
        self.git("checkout", "--quiet", "-b", "worktree-setup")
        os.makedirs(os.path.join(self.root, ".suede"))
        self.vendored = os.path.join(self.root, ".suede", "checks.py")
        shutil.copy(os.path.join(ROOT, "plugin", "scripts", "suede", "checks.py"), self.vendored)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args), cwd=self.root,
                       check=True)

    def write(self, path, text):
        with open(os.path.join(self.root, path), "w") as handle:
            handle.write(text)

    def test_the_vendored_checks_are_not_flagged_before_or_after_commit(self):
        self.assertEqual(checks.marker_violations(self.root, "main", []), [])
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "suede init")
        self.assertEqual(checks.marker_violations(self.root, "main", []), [])

    def test_a_real_todo_beside_them_is_still_flagged(self):
        self.write("app.py", "def save():\n    pass  # TODO: write to disk\n")
        self.assertEqual(checks.marker_violations(self.root, "main", []),
                         ["app.py: pass  # TODO: write to disk"])

    def edit(self, path):
        content = open(os.path.join(self.root, path)).read()
        event = {"tool_input": {"file_path": os.path.join(self.root, path), "content": content}}
        with mock.patch.object(verify.lib, "block") as block:
            verify.lint_edit(event)
        return block

    def test_writing_the_vendored_checks_passes_the_edit_lint(self):
        self.edit(".suede/checks.py").assert_not_called()

    def test_writing_a_todo_elsewhere_fails_the_edit_lint(self):
        self.write("app.py", "x = 1  # FIXME\n")
        self.assertIn("x = 1  # FIXME", self.edit("app.py").call_args[0][0])


class GlobTest(unittest.TestCase):
    def test_patterns(self):
        self.assertTrue(checks.glob_match("README.md", ["*.md"]))
        self.assertTrue(checks.glob_match("docs/guide/intro.md", ["*.md"]))
        self.assertTrue(checks.glob_match("docs/guide/intro.md", ["docs/**"]))
        self.assertTrue(checks.glob_match("migrations/001.sql", ["**/migrations/**"]))
        self.assertTrue(checks.glob_match("db/migrations/001.sql", ["**/migrations/**"]))
        self.assertTrue(checks.glob_match(".github/workflows/ci.yml", [".github/**"]))
        self.assertFalse(checks.glob_match("src/docs.ts", ["docs/**"]))
        self.assertFalse(checks.glob_match("src/app.ts", ["*.md", "docs/**"]))


class TierTest(unittest.TestCase):
    contract = {"high_risk_paths": ["src/auth/**"], "auto_merge_paths": ["*.md", "docs/**"], "ci_trusted": True}

    def test_docs_only_change_is_routine(self):
        self.assertEqual(gate.tier_floor(["README.md", "docs/setup.md"], self.contract), "R2")

    def test_ordinary_code_is_standard(self):
        self.assertEqual(gate.tier_floor(["src/list.ts", "README.md"], self.contract), "R1")

    def test_sensitive_paths_are_sensitive_even_alongside_docs(self):
        self.assertEqual(gate.tier_floor(["README.md", "src/auth/session.ts"], self.contract), "R0")
        self.assertEqual(gate.tier_floor([".github/workflows/ci.yml"], self.contract), "R0")
        self.assertEqual(gate.tier_floor(["suede.json"], self.contract), "R0")
        self.assertEqual(gate.tier_floor(["db/migrations/002_add_users.sql"], {}), "R0")

    def test_no_contract_never_yields_routine(self):
        self.assertEqual(gate.tier_floor(["README.md"], None), "R1")

    def test_declared_tier_can_raise_toward_r0_but_not_lower(self):
        self.assertEqual(gate.effective_tier("R0", "R1"), "R0")
        self.assertEqual(gate.effective_tier("R2", "R1"), "R1")
        self.assertEqual(gate.effective_tier("R1", "R0"), "R0")
        self.assertEqual(gate.effective_tier("R1", "R2"), "R1")
        self.assertEqual(gate.effective_tier(None, "R1"), "R1")


class OwnContractTest(unittest.TestCase):
    """suede-home's own suede.json, where an R1 PR can merge without the owner."""

    def test_a_change_to_what_guards_the_merge_waits_for_the_owner(self):
        with open(os.path.join(ROOT, "suede.json")) as handle:
            contract = json.load(handle)
        guards = ["plugin/scripts/suede/%s.py" % name for name in ("attestation", "gate", "guard", "night")]
        for path in guards + ["plugin/hooks/x", "bin/suede", "machine/x", "suede.json"]:
            with self.subTest(path):
                self.assertEqual(gate.tier_floor(["plugin/scripts/suede/cli.py", path], contract), "R0")


class FormerTierLabelTest(unittest.TestCase):
    """PRs, tasks and ledger events recorded before the rename still say T0, T1 or T2."""

    def test_old_labels_read_as_the_tier_they_were(self):
        self.assertEqual([gate.current_tier(label) for label in ("T2", "T1", "T0")], ["R0", "R1", "R2"])
        self.assertEqual([gate.current_tier(label) for label in ("R0", "R1", "R2", None)], ["R0", "R1", "R2", None])

    def test_old_pr_markers_read_as_their_r_tier(self):
        self.assertEqual(gate.declared_tier("<!-- suede: tier=T2 task=x -->"), "R0")
        self.assertEqual(gate.declared_tier("<!-- suede: tier=T1 task=x -->"), "R1")
        self.assertEqual(gate.declared_tier("<!-- suede: tier=T0 task=x -->"), "R2")
        self.assertEqual(gate.declared_tier("<!-- suede: tier=R1 task=x -->"), "R1")

    def test_an_unknown_label_falls_back_to_the_floor(self):
        declared = gate.declared_tier("<!-- suede: tier=X task=x -->")
        self.assertIsNone(declared)
        self.assertEqual(gate.effective_tier(declared, "R1"), "R1")

    def test_an_old_t2_marker_stays_r0_over_a_standard_floor(self):
        self.assertEqual(gate.effective_tier(gate.declared_tier("<!-- suede: tier=T2 task=x -->"), "R1"), "R0")

    def test_the_refusal_names_the_new_label(self):
        self.assertEqual(gate.renamed_tier_message("T2"), "T2 is now R0 (sensitive)")
        self.assertEqual(gate.renamed_tier_message("T1"), "T1 is now R1 (standard)")
        self.assertEqual(gate.renamed_tier_message("T0"), "T0 is now R2 (routine)")


class RedRunsTest(unittest.TestCase):
    """Which push runs on the base branch make it red. Runs are listed oldest first, each named by its position."""
    CI, DOCS = ".github/workflows/ci.yml", ".github/workflows/docs.yml"

    def red(self, *conclusions, path=CI, workflows=(CI, DOCS)):
        return gate.red_runs(self.runs(path, *conclusions), list(workflows))

    def runs(self, path, *conclusions):
        return [{"path": path, "conclusion": conclusion, "html_url": "run %d" % number,
                 "created_at": "2026-12-14T10:%02d:00Z" % number} for number, conclusion in enumerate(conclusions, 1)]

    def test_the_newest_run_that_failed_makes_the_base_red(self):
        for conclusion in ("failure", "timed_out", "startup_failure"):
            self.assertEqual(self.red("success", conclusion), ["run 2"])

    def test_a_green_run_after_a_red_one_ends_it(self):
        self.assertEqual(self.red("failure", "success"), [])

    def test_a_red_base_stays_red_while_the_next_run_is_going_or_was_cancelled(self):
        self.assertEqual(self.red("failure", None), ["run 1"])
        self.assertEqual(self.red("failure", "cancelled"), ["run 1"])

    def test_quick_merges_that_cancel_each_other_s_runs_leave_a_green_base_green(self):
        self.assertEqual(self.red("success", "cancelled", None), [])

    def test_a_base_with_no_deciding_run_is_not_red(self):
        self.assertEqual(self.red(), [])
        self.assertEqual(self.red("cancelled", "skipped", None), [])

    def test_one_red_workflow_makes_the_base_red_while_a_newer_run_of_another_is_green(self):
        runs = self.runs(self.DOCS, "failure") + self.runs(self.CI, "failure", "success")
        self.assertEqual(gate.red_runs(runs, [self.CI, self.DOCS]), ["run 1"])

    def test_a_workflow_that_is_no_longer_on_the_base_is_ignored(self):
        self.assertEqual(self.red("failure", workflows=[self.DOCS]), [])

    def test_a_path_with_a_ref_is_the_same_workflow(self):
        self.assertEqual(self.red("failure", path=self.CI + "@refs/heads/main"), ["run 1"])


class MergeGateTest(unittest.TestCase):
    contract = TierTest.contract

    def test_green_reviewed_current_pr_can_merge(self):
        self.assertEqual(gate.merge_blockers(pr(), ["pass", "pass"], review([PASS]), None), [])

    def test_no_ci_blocks(self):
        self.assertTrue(gate.merge_blockers(pr(), [], review([PASS]), None))

    def test_failing_or_pending_ci_blocks(self):
        self.assertTrue(gate.merge_blockers(pr(), ["pass", "fail"], review([PASS]), None))
        self.assertTrue(gate.merge_blockers(pr(), ["pass", "pending"], review([PASS]), None))

    def test_being_behind_blocks_only_an_r0_pr_or_one_whose_base_is_red(self):
        self.assertEqual(gate.base_blockers("main", "R1", 2, red=[], conflicts=[]), [])
        self.assertEqual(gate.base_blockers("main", "R2", 2, red=[], conflicts=[]), [])
        self.assertEqual(gate.base_blockers("main", "R0", 2, red=[], conflicts=[]),
                         ["branch is 2 commit(s) behind main, and an R0 PR must contain current main; merge it in and "
                          "let CI re-run"])
        self.assertEqual(len(gate.base_blockers("main", "R0", 2, red=["https://run/1"], conflicts=[])), 2)
        self.assertEqual(gate.base_blockers("main", "R0", 0, red=["https://run/1"], conflicts=[]), [])

    def test_review_must_pass_for_the_current_commit(self):
        self.assertTrue(gate.merge_blockers(pr(), ["pass"], review([]), None))
        self.assertTrue(gate.merge_blockers(pr(), ["pass"], review([gate.REVIEW_MARKER % ("pass", "oldsha")]), None))
        self.assertTrue(gate.merge_blockers(pr(), ["pass"], review([PASS, FAIL]), None))
        self.assertEqual(gate.merge_blockers(pr(), ["pass"], review([FAIL, PASS]), None), [])

    def test_draft_or_closed_blocks(self):
        self.assertTrue(gate.merge_blockers(pr(isDraft=True), ["pass"], review([PASS]), None))
        self.assertTrue(gate.merge_blockers(pr(state="MERGED"), ["pass"], review([PASS]), None))

    def test_automerge_only_for_routine_in_trusted_repos(self):
        self.assertEqual(gate.automerge_blockers(pr(), ["README.md"], self.contract, RECORDED, None), [])
        self.assertTrue(gate.automerge_blockers(pr(), ["src/list.ts"], self.contract, RECORDED, None))
        self.assertTrue(gate.automerge_blockers(pr(), ["README.md"], dict(self.contract, ci_trusted=False), RECORDED, None))
        declared_r1 = pr(body=GOOD_BODY + "\n<!-- suede: tier=R1 task=x -->")
        self.assertTrue(gate.automerge_blockers(declared_r1, ["README.md"], self.contract, RECORDED, None))
        self.assertTrue(gate.automerge_blockers(pr(body=GOOD_BODY), ["README.md"], self.contract, RECORDED, None))

    def test_an_old_t0_docs_pr_automerges_exactly_as_an_r2_one_would(self):
        old = pr(body=GOOD_BODY + "\n<!-- suede: tier=T0 task=docs -->")
        self.assertEqual(gate.automerge_blockers(old, ["README.md"], self.contract, RECORDED, None), [])
        untrusted = dict(self.contract, ci_trusted=False)
        self.assertEqual(gate.automerge_blockers(old, ["README.md"], untrusted, RECORDED, None),
                         gate.automerge_blockers(pr(), ["README.md"], untrusted, RECORDED, None))
        self.assertEqual(gate.automerge_blockers(old, ["README.md"], untrusted, RECORDED, None),
                         ["this repo is not marked `ci_trusted` in suede.json"])

    def test_an_old_t2_pr_never_automerges(self):
        old = pr(body=GOOD_BODY + "\n<!-- suede: tier=T2 task=x -->")
        self.assertIn("PR is declared R0, not R2", gate.automerge_blockers(old, ["README.md"], self.contract, RECORDED, None))

    def test_an_old_t2_pr_needs_a_hands_on_test_on_its_head(self):
        tier = gate.effective_tier(gate.declared_tier("<!-- suede: tier=T2 task=x -->"), "R1")
        self.assertTrue(gate.hands_on_blockers(tier, hands_on([PASS]), without_test=False, posted_test=None))
        tested = gate.TEST_MARKER % ("pass", "abc123")
        self.assertEqual(gate.hands_on_blockers(tier, hands_on([PASS, tested]), without_test=False, posted_test=None), [])

if __name__ == "__main__":
    unittest.main()
