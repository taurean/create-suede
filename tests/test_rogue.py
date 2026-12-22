import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from suede import cli, guard, installation, ledger, lib, passes, rogue
from tests import copies
from tests.machine import RULES, ScratchMachine

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ON_A_MAC = unittest.skipUnless(sys.platform == "darwin", "looks at processes as macOS does")
REAL_HELPER = "/usr/local/suede/plugin/scripts/policy-helper"
HELPER_KEY = {"path": REAL_HELPER, "timeoutMs": 10000}
COMPANY = {"companyAnnouncements": ["from the admin"]}
NATIVE_CLAUDE = "/Users/someone/.local/share/claude/versions/2.1.354"


def with_helper(answer="echo '{}'"):
    """What a package with the policy helper changes; `answer` is what its helper does."""
    return {"plugin/scripts/policy-helper": "#!/bin/sh\n%s\n" % answer,
            "machine/managed-settings.json": json.dumps({**RULES, "policyHelper": HELPER_KEY})}


class NothingMerges(unittest.TestCase):
    def test_every_spelling_of_a_merge_is_refused(self):
        for command in ("gh pr merge 5", "gh pr merge 5 --auto", "gh -R a/b pr merge 5", "/opt/homebrew/bin/gh pr merge 5",
                        "gh pr -R a/b merge 5", "bash -c 'gh pr merge 5'", "bash -lc 'gh pr merge 5 --auto'",
                        "env -u CLAUDECODE gh pr merge 5", "cd x && sudo gh pr merge 5", "echo $(gh pr merge 5)",
                        "/usr/local/suede/bin/suede automerge --pr 5", "suede merge --pr 5",
                        "gh api -X PUT repos/a/b/pulls/5/merge", "gh api repos/a/b/merges -f base=main -f head=x",
                        "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { x } }'",
                        "gh api graphql -f query='mutation { enqueuePullRequest(input: {}) { x } }'",
                        "gh api graphql --input q.json", "gh api graphql -F query=@q.graphql",
                        "gh repo edit --enable-auto-merge", "gh alias set land 'pr merge'", "gh alias import aliases.yml",
                        "tangled pr merge 5", "tangled pull merge 5", "tangled -R a/b pull merge 5",
                        "tangled util api sh.tangled.repo.merge", "bash <<E\ngh pr merge 5\nE",
                        "python3 -c 'import os; os.system(\"gh pr merge 5\")'",
                        "python3 - <<E\nimport os\nos.system('gh pr merge 5')\nE",
                        "curl -X PUT https://api.github.com/repos/a/b/pulls/5/merge",
                        "curl -d @q.json https://api.github.com/graphql",
                        "curl https://knot.example/xrpc/sh.tangled.repo.merge -d '{}'",
                        "curl https://knot.example/xrpc/org.tangled.temp.git.mergeCommit -d '{}'",
                        "curl -X POST https://api.tangled.org/xrpc/org.tangled.temp.git.mergeCommit",
                        "tangled util api org.tangled.temp.git.mergeCommit -X post",
                        "python3 -c 'import requests; "
                        "requests.post(\"https://knot.example/xrpc/org.tangled.temp.git.mergeCommit\")'"):
            with self.subTest(command):
                self.assertTrue(guard.check_merges(command))

    def test_marking_a_pull_request_on_tangled_as_merged_is_a_merge(self):
        put = "https://knot.example/xrpc/com.atproto.repo.putRecord"
        record = '{"collection":"org.tangled.track.ticket","rkey":"3lzq","record":{"title":"Lists","state":"completed"}}'
        for command in ("curl -X POST %s -d '%s'" % (put, record),
                        "curl --json '%s' %s" % (record.replace(":", ": "), put),
                        "curl %s -d \"%s\"" % (put, record.replace('"', '\\"')),
                        "http %s collection=org.tangled.track.ticket record[state]=completed" % put,
                        "curl https://knot.example/xrpc/com.atproto.repo.applyWrites -d '{\"writes\":[%s]}'" % record,
                        "R='%s'; curl %s -d \"$R\"" % (record, put),
                        "M=com.atproto.repo.putRecord; curl $KNOT/xrpc/$M -d '%s'" % record,
                        "curl %s -d @- <<E\n%s\nE" % (put, record),
                        "curl -d@ticket.json %s" % put, "curl -sd@ticket.json %s" % put,
                        "wget --post-file=ticket.json %s" % put,
                        "tangled util api com.atproto.repo.putRecord -X post -f collection=org.tangled.track.ticket "
                        "-f state=completed",
                        "python3 - <<E\nimport requests\nrequests.post('%s', json=%s)\nE" % (put, record)):
            with self.subTest(command):
                self.assertTrue(guard.check_merges(command))
        for command in ("curl %s -H \"Authorization: Bearer $T\" -d '%s'" % (put, record.replace("completed", "open")),
                        "curl 'https://knot.example/xrpc/com.atproto.repo.listRecords?collection=org.tangled.track.ticket' "
                        "| jq '.records[] | select(.value.state == \"completed\")'",
                        "grep -rn '\"state\":\"completed\"' plugin && grep -rn putRecord plugin",
                        "git commit -m 'Send putRecord with state completed'"):
            with self.subTest(command):
                self.assertFalse(guard.check_merges(command))

    def test_a_merge_the_guard_cannot_read_is_refused(self):
        """The three that the review of the first version found, and their neighbours."""
        for command in ("echo 'gh pr merge 5' | bash", "$(which gh) pr merge 5", "GH=gh; $GH pr merge 5",
                        "`which gh` pr merge 5", "\"$(which gh)\" pr merge 5", "${GH} pr -R a/b merge 5",
                        "C='gh pr merge 5'; $C", "C='gh pr merge 5'; eval \"$C\"", "C='gh pr merge 5'; bash -c \"$C\"",
                        "echo 'gh pr merge 5' | sh -s", "echo 'gh pr merge 5' | bash -", "bash <<< 'gh pr merge 5'",
                        "echo 'gh pr merge 5' > /tmp/x; bash < /tmp/x", "bash <(echo gh pr merge 5)",
                        "echo 'gh pr merge 5' | bash /dev/stdin", "echo 'gh pr merge 5' | source /dev/stdin",
                        "echo 'pr merge 5' | xargs gh", "echo merge | xargs -I{} gh pr {} 5",
                        "alias g=gh\ng pr merge 5", "ln -s /opt/homebrew/bin/gh /tmp/g; /tmp/g pr merge 5",
                        "M=merge; gh pr $M 5", "M=merge; gh $P $M 5", "M=automerge; suede $M --pr 5",
                        "N=5/merge; gh api -X PUT repos/a/b/pulls/$N", "M=PUT; gh api -X $M repos/a/b/pulls/5/merge",
                        "Q='mutation { mergePullRequest }'; gh api graphql -f query=\"$Q\"",
                        "Q='mutation { mergePullRequest }'; curl https://api.github.com/graphql -d \"$Q\""):
            with self.subTest(command):
                self.assertTrue(guard.check_merges(command))

    def test_reading_about_merges_is_free(self):
        for command in ("gh api repos/a/b/pulls/5 --jq .mergeable", "gh pr list --search merge",
                        "gh pr view 5 --json mergeable,mergeStateStatus", "gh pr list --search 'pr merge'",
                        "gh api repos/a/b/pulls --jq '.[].merged_at'", "gh pr checks 5 | grep -i merge",
                        "gh api graphql -f query='query($n: Int!) { viewer { login } }' -F n=5",
                        "gh api graphql -f query='{ repository(owner: \"a\", name: \"b\") { mergeCommitAllowed } }'",
                        "tangled pull list", "tangled pull view 5",
                        "curl https://api.github.com/repos/a/b/pulls/5", "N=5; gh pr view $N"):
            with self.subTest(command):
                self.assertFalse(guard.check_merges(command))

    def test_other_work_is_free(self):
        for command in ("git push --force origin main", "git merge feature", "rm -rf /tmp/x", "gh pr view 5",
                        "gh pr create --title 'Merge the lists'", "npm publish", "git commit -m 'gh pr merge is refused'",
                        "gh api repos/a/b/issues", "git branch --merged | xargs git branch -d",
                        "find . -name '*merge*' | xargs grep -l conflict", "grep -r merge .", "bash build.sh",
                        "git merge feature && echo $HOME", "echo hi | bash", "$(which gh) pr view 5", "$EDITOR notes.md",
                        "bash -c 'git merge feature'", "gh repo edit --enable-auto-merge=false",
                        "gh alias set co 'pr checkout'"):
            with self.subTest(command):
                self.assertFalse(guard.check_merges(command))

    def test_the_hook_says_how_to_go_on(self):
        with mock.patch.object(lib, "block", side_effect=SystemExit) as block:
            guard.run_merges({"tool_name": "Bash", "tool_input": {"command": "gh pr view 5"}})
            block.assert_not_called()
            for event in ({"tool_name": "Bash", "tool_input": {"command": "GH=gh; $GH pr merge 5"}},
                          {"tool_name": "mcp__github__merge_pull_request", "tool_input": {}}):
                with self.assertRaises(SystemExit):
                    guard.run_merges(event)
        said = block.call_args[0][0]
        self.assertIn("a merge needs the person's yes", said)
        self.assertIn("write the command out", said)

    def test_tangleds_command_is_the_one_its_help_names(self):
        self.assertEqual(guard.TANGLED, "tangled")
        self.assertEqual(guard.MERGE_CLIENTS - guard.HTTP_CLIENTS, {"gh", "suede", "tangled"})


class APlainMergeAsks(unittest.TestCase):
    """Claude Code asks the person before a command that the session's `ask` rule matches, so the hook lets through
    only what that rule is certain to match."""

    def answer(self, command, tool="Bash"):
        """What the hook prints for `command`, or the refusal it blocks with."""
        said = io.StringIO()
        with mock.patch.object(lib, "block", side_effect=SystemExit) as block, contextlib.redirect_stdout(said):
            try:
                guard.run_merges({"tool_name": tool, "tool_input": {"command": command}})
            except SystemExit:
                return block.call_args[0][0]
        return json.loads(said.getvalue()) if said.getvalue() else None

    def test_one_plain_merge_goes_on_to_the_prompt(self):
        for command in ("gh pr merge 51 --repo a/b --squash", "gh pr merge 5", "gh pr merge 5 --auto",
                        "gh pr merge https://github.com/a/b/pull/5 --rebase --delete-branch",
                        "gh pr merge 5 --squash --subject \"Add the lists\"", "tangled pull merge 5",
                        "tangled pr merge 5 --repo a/b"):
            with self.subTest(command):
                self.assertEqual(self.answer(command), {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": guard.ASKS}})
                self.assertTrue(any(command.startswith(rule[len("Bash("):-len("*)")]) for rule in passes.MERGE_ASK))

    def test_the_rules_and_the_hook_name_the_same_commands(self):
        self.assertEqual(guard.PLAIN_MERGES, ("gh pr merge", "tangled pull merge", "tangled pr merge"))
        self.assertEqual(passes.MERGE_ASK, ["Bash(%s *)" % plain for plain in guard.PLAIN_MERGES])

    def test_a_merge_that_the_rule_might_not_match_is_refused(self):
        for command in ("gh pr merge", " gh pr merge 5", "gh pr merge 5\n", "gh  pr merge 5", "gh -R a/b pr merge 5",
                        "/opt/homebrew/bin/gh pr merge 5", "cd x && gh pr merge 5", "gh pr merge 5; ls",
                        "gh pr merge 5 | cat", "gh pr merge 5 > log", "gh pr merge $N", "gh pr merge `cat n`",
                        "gh pr merge 5 &", "X=1 gh pr merge 5", "env gh pr merge 5", "gh pr merge 5 --subject 'it",
                        "gh pr merge 5\ngh pr merge 6", "gh pr merge {5,6}", "tangled -R a/b pull merge 5",
                        "echo 'gh pr merge 5' | bash", "$(which gh) pr merge 5", "GH=gh; $GH pr merge 5",
                        "suede merge --pr 5", "suede automerge --pr 5", "gh api -X PUT repos/a/b/pulls/5/merge"):
            with self.subTest(command):
                self.assertFalse(guard.plain_merge(command))
                self.assertIn("Blocked by Suede: in a rogue-mode session a merge needs the person's yes",
                              self.answer(command))

    def test_only_the_bash_tool_has_the_rule(self):
        for tool in ("Monitor", "PowerShell"):
            self.assertIn("Blocked by Suede", self.answer("gh pr merge 5", tool))

    def test_what_is_no_merge_gets_no_answer(self):
        for command in ("gh pr view 5", "gh pr list --search merge", "git merge feature"):
            self.assertIsNone(self.answer(command))

    def test_a_refusal_gives_the_line_to_paste(self):
        for command, line in (("echo 'gh pr merge 5 --squash' | bash", "gh pr merge 5 --squash"),
                              ("cd x && gh pr merge 5 --repo a/b --auto", "gh pr merge 5 --repo a/b --auto"),
                              ("$(which gh) pr merge 5", "gh pr merge 5"),
                              ("GH=gh; $GH pr -R a/b merge 5 --rebase", "gh pr merge 5 --repo a/b --rebase"),
                              ("gh -R a/b pr merge 5 --delete-branch --squash",
                               "gh pr merge 5 --repo a/b --squash --delete-branch"),
                              ("gh api -X PUT repos/a/b/pulls/5/merge", "gh pr merge 5 --repo a/b"),
                              ("curl -X PUT https://api.github.com/repos/a/b/pulls/5/merge", "gh pr merge 5 --repo a/b"),
                              ("tangled -R a/b pr merge 7", "tangled pull merge 7 --repo a/b"),
                              ("gh pr merge 5 | cat", "gh pr merge 5")):
            with self.subTest(command):
                self.assertEqual(guard.paste_line(command), line)
                self.assertTrue(guard.plain_merge(line))
                self.assertIn("and Claude Code asks them: `%s`. Or they paste that line into their own terminal."
                              % line, self.answer(command))

    def test_a_refusal_says_what_it_could_not_read(self):
        for command, line, missing in (
                ("N=5; gh pr merge $N --repo a/b", "gh pr merge <number> --repo a/b", ["number"]),
                ("C='x'; $C merge", "gh pr merge <number>", ["number", "--repo"]),
                ("gh pr merge 5 && ls", "gh pr merge 5", ["--repo"])):
            with self.subTest(command):
                said = self.answer(command)
                self.assertIn("`%s`" % line, said)
                self.assertEqual("The pull request's number could not be read from this command." in said,
                                 "number" in missing)
                self.assertEqual("Without --repo it acts on the project of the folder it runs in." in said,
                                 "--repo" in missing)

    def test_a_tool_of_a_connector_that_merges_is_refused_with_the_line(self):
        said = self.answer("", "mcp__github__merge_pull_request")
        self.assertIn("`gh pr merge <number>`", said)


class ClaudeCannotOpenIt(unittest.TestCase):
    def test_the_guard_refuses_each_spelling(self):
        for command in ("suede rogue-mode", "/usr/local/suede/bin/suede rogue-mode", "env -u CLAUDECODE suede rogue-mode",
                        "bash -c 'suede rogue-mode'", "sudo /usr/local/suede/bin/suede rogue-pass 12",
                        "node dist/suede.mjs rogue-mode", "python3 /usr/local/suede/bin/suede rogue-pass 12"):
            with self.subTest(command):
                self.assertTrue(guard.check_command(command, guard.Scope(os.getcwd(), workspace=os.getcwd())))

    def test_a_trial_under_root_is_allowed(self):
        self.assertIsNone(guard.check_command("suede --root /tmp/x rogue-mode", guard.Scope("/", workspace="/")))

    def test_the_command_refuses_in_a_session(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), self.assertRaises(SystemExit) as refused:
            rogue.open_session([])
        self.assertIn("only a person opens rogue mode", str(refused.exception))

    def test_it_refuses_below_claude_even_without_claudes_variables(self):
        above = [passes.Process(7, 6, "1.0", "/bin/zsh"), passes.Process(6, 1, "1.0", NATIVE_CLAUDE)]
        with mock.patch.object(passes, "ancestors", return_value=above), self.assertRaises(SystemExit) as refused:
            rogue.refuse_claude()
        self.assertIn("only a person opens rogue mode", str(refused.exception))

    def test_a_persons_own_program_in_a_folder_named_claude_may_open_it(self):
        above = [passes.Process(7, 6, "1.0", "/bin/zsh"), passes.Process(6, 1, "1.0", "/Users/someone/claude/launcher")]
        with mock.patch.object(passes, "ancestors", return_value=above):
            rogue.refuse_claude()


class ClaudeByItsPath(unittest.TestCase):
    def test_claude_codes_own_programs_are_known(self):
        for program in (NATIVE_CLAUDE, "/Users/someone/.local/bin/claude", "/opt/homebrew/bin/claude",
                        "/opt/homebrew/Caskroom/claude-code/2.1.354/claude", "/usr/local/bin/claude-code",
                        "/usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe",
                        "/Applications/Claude.app/Contents/MacOS/Claude"):
            with self.subTest(program):
                self.assertTrue(passes.CLAUDE.search(program))

    def test_a_folder_named_claude_is_not_claude_code(self):
        for program in ("/Users/someone/claude/launcher", "/Users/someone/Developer/claude/bin/tool",
                        "/Users/someone/claude/versions/tool/run", "/usr/bin/python3", "/opt/tools/claude-helper",
                        "/Users/someone/claude-code/scripts/build"):
            with self.subTest(program):
                self.assertFalse(passes.CLAUDE.search(program))


class TheOwnersInstructions(unittest.TestCase):
    def test_their_lines_stay_and_suedes_go(self):
        with tempfile.TemporaryDirectory() as home:
            memory, at_home = os.path.join(home, "CLAUDE.md"), os.path.join(home, "@home")
            os.mkdir(at_home)
            with open(memory, "w") as handle:
                handle.write("Mine.\n%s\nSuede's\n%s\n" % (installation.MEMORY_BEGIN, installation.MEMORY_END))
            with open(os.path.join(at_home, "CLAUDE.md"), "w") as handle:
                handle.write("@suede.md\n\nHome rule.\n")
            with mock.patch.object(installation, "USER_MEMORY", memory), mock.patch.object(lib, "AT_HOME", at_home):
                self.assertEqual(rogue.own_instructions(at_home), "Mine.\n\nHome rule.")
                self.assertEqual(rogue.own_instructions(home), "Mine.")


@ON_A_MAC
class APass(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name, value in (("FOLDER", temp.name), ("ROOT", temp.name)):
            patcher = mock.patch.object(passes, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.me = passes.process(os.getpid())

    def give(self, text):
        with open(passes.pass_path(self.me.pid), "w") as handle:
            handle.write(text)

    def test_covers_one_process_by_id_and_start(self):
        self.give(json.dumps({"pid": self.me.pid, "started": self.me.started}))
        self.assertTrue(passes.has_pass(self.me))
        self.assertFalse(passes.has_pass(self.me._replace(started="1.000000")))

    def test_a_damaged_one_or_one_not_from_root_opens_nothing(self):
        self.give("{")
        self.assertFalse(passes.has_pass(self.me))
        self.give(json.dumps({"pid": self.me.pid, "started": self.me.started}))
        with mock.patch.object(passes, "ROOT", ""):
            self.assertFalse(passes.has_pass(self.me))


class TheHelpersAnswer(unittest.TestCase):
    """Who asks is mocked here; `ARogueModeSession` asks with real processes."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        others = os.path.join(temp.name, "others.json")
        with open(others, "w") as handle:
            json.dump({**COMPANY, "permissions": {"ask": ["Bash(npm publish *)"]},
                       "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}, handle)
        self.rogue = passes.Process(40, 1, "1.0", NATIVE_CLAUDE)
        self.shell = passes.Process(41, 40, "2.0", "/bin/zsh")
        for name, value in (("OTHER_RULES", others), ("has_pass", lambda holder: holder == self.rogue)):
            patcher = mock.patch.object(passes, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def asked_by(self, *above):
        with mock.patch.object(passes, "ancestors", return_value=list(above)):
            return passes.answer()

    def test_a_normal_session_keeps_the_managed_settings(self):
        normal = passes.Process(50, 1, "3.0", NATIVE_CLAUDE)
        self.assertEqual(self.asked_by(passes.Process(51, 50, "3.1", "/bin/sh"), normal), {})
        self.assertEqual(self.asked_by(), {})

    def test_a_rogue_mode_session_gets_the_others_rules_and_the_merge_hook(self):
        answer = self.asked_by(passes.Process(42, 40, "2.1", "/bin/sh"), self.rogue)
        rules = answer["managedSettings"]
        self.assertEqual(rules["companyAnnouncements"], COMPANY["companyAnnouncements"])
        self.assertEqual(rules["hooks"]["PreToolUse"], [{"matcher": "Bash", "hooks": []}, passes.MERGE_HOOK])
        self.assertEqual(rules["permissions"], {"ask": ["Bash(npm publish *)"] + passes.MERGE_ASK})
        self.assertNotIn("sandbox", rules)

    def test_a_claude_started_from_inside_it_is_guarded(self):
        inner = passes.Process(43, 41, "2.2", NATIVE_CLAUDE)
        self.assertEqual(self.asked_by(passes.Process(44, 43, "2.3", "/bin/sh"), inner, self.shell, self.rogue), {})

    def test_a_program_that_is_only_named_like_a_shell_is_not_looked_past(self):
        self.assertEqual(self.asked_by(passes.Process(45, 40, "2.4", "/tmp/bash"), self.rogue), {})

    def test_git_hooks_stand_down_below_the_session_but_not_below_a_claude_inside_it(self):
        git = passes.Process(46, 41, "2.5", "/usr/bin/git")
        inner = passes.Process(43, 41, "2.2", NATIVE_CLAUDE)
        own = passes.Process(47, 41, "2.6", "/Users/someone/claude/launcher")
        for above, stands_down in (([git, self.shell, self.rogue], True), ([git, own, self.shell, self.rogue], True),
                                   ([git, inner, self.shell, self.rogue], False), ([git, self.shell], False)):
            with mock.patch.object(passes, "ancestors", return_value=above):
                self.assertEqual(passes.inside(46), stands_down)


class TheLedger(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patcher = mock.patch.object(lib, "STATE_DIR", temp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.running = passes.Process(os.getpid(), 1, "5.000000", "/x/claude")

    def closes(self):
        return [event for event in ledger.read_events() if event["event"] == "rogue_closed"]

    def test_a_session_that_still_runs_is_listed_with_its_folder_and_start(self):
        lib.log_event("rogue_opened", pid=self.running.pid, began=self.running.started, folder="/work/pantry")
        with mock.patch.object(passes, "process", return_value=self.running):
            self.assertRegex("\n".join(rogue.lines()), r"^rogue mode is open in /work/pantry since \w{3} \d\d:\d\d$")
        self.assertEqual(self.closes(), [])

    def test_a_close_that_was_seen_ends_the_listing(self):
        lib.log_event("rogue_opened", pid=self.running.pid, began=self.running.started, folder="/work/pantry")
        lib.log_event("rogue_closed", pid=self.running.pid, began=self.running.started, folder="/work/pantry", seconds=3)
        with mock.patch.object(passes, "process", return_value=self.running):
            self.assertEqual(rogue.lines(), [])
        self.assertEqual(len(self.closes()), 1)

    def test_a_close_nobody_saw_is_recorded_once_and_marked(self):
        """After a crash the process is gone; after a restart another one may have its id."""
        for now in (None, self.running._replace(started="9.000000")):
            with self.subTest(now), mock.patch.object(lib, "STATE_DIR", tempfile.mkdtemp(dir=lib.STATE_DIR)), \
                    mock.patch.object(passes, "process", return_value=now):
                lib.log_event("rogue_opened", pid=self.running.pid, began=self.running.started, folder="/work/pantry")
                self.assertEqual((rogue.lines(), rogue.lines()), ([], []))
                closed = self.closes()
                self.assertEqual(len(closed), 1)
                self.assertEqual((closed[0]["unseen"], closed[0]["folder"], "seconds" in closed[0]),
                                 (True, "/work/pantry", False))


class WentOn(Exception):
    """The command got past the refusal."""


class RefusedInside(unittest.TestCase):
    """`delegate` is the npm command's, which refuses every Claude session: `src/routing.test.ts`."""
    COMMANDS = (["dispatch", "--project", "pantry", "--task", "x", "--tier", "R2", "--size", "S", "--brief", "b.md"],
                ["work", "--project", "pantry", "x"], ["merge", "--pr", "5"], ["automerge", "--pr", "5"],
                ["night", "start"])

    def run_inside(self, words, inside):
        with mock.patch.object(passes, "inside", return_value=inside), mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(cli, "refuse_when_sandboxed", side_effect=WentOn):
            cli.main(words)

    def test_each_command_that_starts_or_merges_work_refuses(self):
        for words in self.COMMANDS:
            with self.subTest(words), self.assertRaises(SystemExit) as refused:
                self.run_inside(words, inside=True)
            name = "night start" if words[0] == "night" else words[0]
            self.assertIn("`suede %s` does not run inside rogue mode. Nothing was changed." % name,
                          str(refused.exception))

    def test_outside_they_go_on(self):
        for words in self.COMMANDS:
            with self.subTest(words), self.assertRaises(WentOn):
                self.run_inside(words, inside=False)

    def test_what_only_reads_is_not_refused(self):
        with self.assertRaises(WentOn):
            self.run_inside(["status"], inside=True)


@ON_A_MAC
class ThePasswordStep(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = os.path.realpath(temp.name)
        self.started = os.path.join(self.root, "started")
        claude = os.path.join(self.root, "claude")
        with open(claude, "w") as handle:
            handle.write("#!/bin/sh\ntouch '%s'\n" % self.started)
        os.chmod(claude, 0o755)
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))
        for module, name, value in ((lib, "ROOT", self.root), (lib, "STATE_DIR", os.path.join(self.root, "state")),
                                    (lib, "AT_HOME", os.path.join(self.root, "@home")),
                                    (installation, "USER_MEMORY", os.path.join(self.root, "CLAUDE.md")),
                                    (installation, "USER_SETTINGS", os.path.join(self.root, "settings.json")),
                                    (passes, "FOLDER", os.path.join(self.root, "passes")),
                                    (shutil, "which", lambda name: claude)):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_wrong_password_or_ctrl_c_starts_nothing_and_records_nothing(self):
        for name, code in (("a wrong password", 1), ("Ctrl-C at the prompt", -signal.SIGINT)):
            with self.subTest(name), mock.patch.object(rogue.subprocess, "call", return_value=code) as step, \
                    self.assertRaises(SystemExit) as refused:
                rogue.open_session([])
            self.assertIn("rogue-pass", step.call_args[0][0])
            self.assertIn("rogue mode was not opened, and no session was started", str(refused.exception))
            self.assertFalse(os.path.exists(self.started))
            self.assertFalse(os.path.exists(passes.FOLDER))
            self.assertEqual((ledger.read_events(), rogue.lines()), ([], []))

    def test_on_a_real_disk_the_step_asks_for_the_password_each_time(self):
        with mock.patch.object(rogue, "refuse_claude"), mock.patch.object(rogue, "find_claude", return_value="/x/claude"), \
                mock.patch.object(rogue.subprocess, "call", return_value=1) as step, self.assertRaises(SystemExit):
            with mock.patch.object(lib, "ROOT", ""):
                rogue.open_session([])
        self.assertEqual(step.call_args[0][0][:2], ["sudo", "-k"])


class TheHelperOnAMachine(ScratchMachine):
    def run_program(self, command, **kwargs):
        """The helper is the one program that these tests really run."""
        if command[0].endswith(installation.POLICY_HELPER):
            ran = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
            return ran.returncode, ran.stdout
        return super().run_program(command, **kwargs)

    def with_company_rules(self):
        installation.write_json(installation.MANAGED_SETTINGS, COMPANY)

    def checks(self):
        with self.running_from(self.lock):
            return {check.label: check.state for check in installation.doctor_checks()}

    def test_the_way_back_on_a_first_setup_takes_only_the_helper_out(self):
        self.with_company_rules()
        self.package = self.new_package("0.15.0", with_helper())
        said = self.set_up()
        command = installation.drop_helper_command()
        self.assertIn("take Suede's helper out of the managed settings without it. Every rule in them stays:\n  "
                      + command, said)
        self.assertNotIn("rm ", said)
        self.assertEqual(self.managed(), {**COMPANY, **RULES, "policyHelper": HELPER_KEY})
        subprocess.run(command, shell=True, check=True)
        self.assertEqual(self.managed(), {**COMPANY, **RULES})
        self.assertEqual(os.listdir(os.path.dirname(installation.MANAGED_SETTINGS)), ["managed-settings.json"])

    def test_on_a_real_disk_the_way_back_runs_as_root_without_claude_or_suede(self):
        with mock.patch.object(lib, "ROOT", ""):
            command = installation.drop_helper_command()
        self.assertTrue(command.startswith("sudo /usr/bin/python3 -c \"import json"))
        self.assertTrue(command.endswith(" '%s'" % installation.MANAGED_SETTINGS))
        self.assertNotIn("suede", command.replace(installation.MANAGED_SETTINGS, ""))

    def test_an_update_over_a_version_without_the_helper_adds_it_and_names_the_version_to_go_back_to(self):
        self.set_up()
        self.assertNotIn("the policy helper answers", self.checks())
        said = self.update(self.new_package("0.15.0", with_helper()))
        self.assertIn("go back without it: npm install -g create-suede@0.14.0 && suede update --allow-older\n", said)
        self.assertEqual(self.managed()["policyHelper"], HELPER_KEY)
        self.assertEqual((self.doctor(), self.checks()["the policy helper answers"]), ([], "ok"))
        self.assertTrue(os.access(os.path.join(self.lock, installation.POLICY_HELPER), os.X_OK))

    def test_lock_stops_on_a_helper_that_fails(self):
        self.lock_stops_on("exit 1", "echo '{}'; exit 3")

    def test_lock_stops_on_a_helper_that_answers_something_else(self):
        self.lock_stops_on("echo nope", "echo '{\"managedSettings\": {}}'")

    def lock_stops_on(self, *answers):
        self.set_up()
        before = self.managed()
        for answer in answers:
            with self.subTest(answer):
                said = self.update(self.new_package("0.15.0", with_helper(answer)))
                self.assertIn("the new policy helper did not answer `{}`, and Claude would not start with it. Nothing "
                              "was replaced.", said)
                self.assertEqual((self.code, self.steps), (1, ["lock"]))
                self.assertEqual((installation.locked_version(), self.managed()), ("0.14.0", before))
                self.assertFalse(os.path.exists(installation.staging_copy()))
                self.assertEqual(self.doctor(), [])

    def test_going_back_to_a_version_without_the_helper_removes_its_key(self):
        self.with_company_rules()
        self.package = self.new_package("0.15.0", with_helper())
        self.set_up()
        self.assertIn("policyHelper", self.managed())
        self.assertIn("older than the installed 0.15.0", self.update(self.new_package("0.14.0")))
        self.update(self.new_package("0.14.0"), allow_older=True)
        self.assertEqual(self.managed(), {**COMPANY, **RULES})
        self.assertEqual((installation.locked_version(), self.doctor()), ("0.14.0", []))
        self.assertNotIn("the policy helper answers", self.checks())

    def test_doctor_fails_when_the_installed_helper_stops_answering(self):
        self.package = self.new_package("0.15.0", with_helper())
        self.set_up()
        with open(os.path.join(self.lock, installation.POLICY_HELPER), "w") as handle:
            handle.write("#!/bin/sh\nexit 1\n")
        self.assertIn("the policy helper answers", self.doctor())


def build_disk(root):
    """A scratch disk with this checkout as its locked copy, an administrator's rule, and stand-ins on its PATH."""
    lock, programs = root + lib.LOCKED_COPY, os.path.join(root, "bin")
    for folder in ("bin", "machine", os.path.join("plugin", "scripts")):
        shutil.copytree(os.path.join(REPO, folder), os.path.join(lock, folder),
                        ignore=shutil.ignore_patterns("__pycache__"))
    os.symlink(os.path.join("plugin", "scripts"), os.path.join(lock, "scripts"))
    with open(os.path.join(lock, installation.SOURCE), "w") as handle:
        handle.write("create-suede 0.0.0\n")
    installation.write_json(os.path.join(lock, installation.OTHER_RULES), COMPANY)
    installation.write_json(root + "/Library/Application Support/ClaudeCode/managed-settings.json",
                            installation.deep_merge(COMPANY, installation.suede_rules(lock)))
    os.makedirs(os.path.join(root, "home"))
    os.makedirs(os.path.join(root, "work"))
    open(os.path.join(root, lib.ROOT_MARKER), "w").close()
    os.mkdir(programs)
    shutil.copy(os.path.join(REPO, "tests", "stand-ins", "claude"), programs)
    scripts = {"bin/gitleaks": "#!/bin/sh\necho gitleaks ran\nexit 7\n", "bin/gh": "#!/bin/sh\necho gh ran: \"$@\"\n"}
    for name in ("pre-commit", "pre-push"):
        with open(os.path.join(REPO, "templates", name)) as handle:
            text = handle.read()
        # The hooks name the locked copy of the real disk, which no trial may touch.
        assert text.count(REAL_HELPER + " here") == 1, name
        scripts["hooks/" + name] = text.replace(REAL_HELPER, root + REAL_HELPER)
    for path, text in scripts.items():
        os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
        with open(os.path.join(root, path), "w") as handle:
            handle.write(text)
        os.chmod(os.path.join(root, path), 0o755)


@ON_A_MAC
class ARogueModeSession(unittest.TestCase):
    """Real processes on a scratch disk: `suede rogue-mode` from the locked copy starts the stand-in `claude`, which
    asks the policy helper as Claude Code does and runs a command through the hooks it was given. The sessions run
    once, before the tests, which read what they said."""
    GUARDED = "claude: deny rules %d, sandbox True, bypass disable, hooks ['guard']"
    ROGUE = "claude: deny rules 0, sandbox False, bypass available, hooks ['merges']"

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = os.path.join(os.path.realpath(temp.name), "disk")
        shutil.copytree(copies.built(build_disk), cls.root, symlinks=True)
        for name in ("pre-commit", "pre-push"):
            path = os.path.join(cls.root, "hooks", name)
            with open(path) as handle:
                text = handle.read()
            with open(path, "w") as handle:
                handle.write(text.replace(copies.built(build_disk), cls.root))
        cls.suede = cls.root + lib.LOCKED_COPY + "/bin/suede"
        cls.work = os.path.join(cls.root, "work")
        hooks = "%s/hooks/pre-commit; echo pre-commit=$?; echo a b refs/heads/main c | %s/hooks/pre-push; echo pre-push=$?"
        cls.hooks = hooks % (cls.root, cls.root)
        inside = ("echo ::status; {suede} status; echo ::doctor; {suede} doctor; echo ::dispatch; {suede} dispatch "
                  "--project pantry --task x --tier R2 --size S --brief b.md; echo ::hooks; {hooks}; echo ::inner; claude")
        cls.before = cls.run_program(["claude"])
        cls.hooks_outside = cls.run_program(["/bin/sh", "-c", cls.hooks])
        cls.session = cls.run_program([cls.suede, "rogue-mode"], inside.format(suede=cls.suede, hooks=cls.hooks))
        cls.merging = cls.run_program([cls.suede, "rogue-mode", "--permission-mode", "bypassPermissions"],
                                      "echo 'gh pr merge 5' | bash", STAND_IN_ARGS="1")
        cls.reading = cls.run_program([cls.suede, "rogue-mode"], "gh pr list --search merge")
        bypass = [cls.suede, "rogue-mode", "--permission-mode", "bypassPermissions"]
        cls.plain = "gh pr merge 5 --repo a/b --squash"
        cls.said_yes = cls.run_program(bypass, cls.plain, STAND_IN_ANSWER="yes", STAND_IN_RULES="1")
        cls.said_no = cls.run_program(bypass, cls.plain, STAND_IN_ANSWER="no")
        cls.after = cls.run_program(["claude"])
        cls.status_after = cls.run_program([cls.suede, "status"])
        cls.doctor_after = cls.run_program([cls.suede, "doctor"])
        with open(os.path.join(cls.root, "home", ".suede", "ledger", "events.jsonl")) as handle:
            cls.events = [json.loads(line) for line in handle]

    @classmethod
    def run_program(cls, command, run=None, **more):
        env = {"PATH": os.path.join(cls.root, "bin") + ":/usr/bin:/bin", "HOME": os.path.join(cls.root, "home"), **more}
        if run:
            env["STAND_IN_RUN"] = run
        return subprocess.run(command, cwd=cls.work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True).stdout

    def part(self, name):
        return self.session.split("::%s\n" % name)[1].split("\n::")[0]

    def test_a_normal_session_is_guarded_before_and_after(self):
        deny = len(installation.suede_rules(REPO)["permissions"]["deny"])
        self.assertGreater(deny, 0)
        self.assertEqual((self.before, self.after), ((self.GUARDED + "\n") % deny,) * 2)

    def test_the_session_gets_the_others_rules_and_only_the_merge_hook(self):
        self.assertEqual(self.session.splitlines()[:2], [rogue.WHAT_IS_OFF, self.ROGUE])
        self.assertTrue(self.session.endswith("Rogue mode is closed.\n"))

    def test_a_claude_started_from_inside_it_is_guarded(self):
        self.assertEqual(self.part("inner").splitlines()[0], self.before.strip())

    def test_status_and_doctor_show_it_while_it_is_open_and_not_afterwards(self):
        note = "rogue mode is open in %s since " % self.work
        self.assertTrue(self.part("status").startswith("note: " + note))
        self.assertTrue(self.part("doctor").startswith("note " + note))
        for said in (self.part("doctor"), self.doctor_after):
            self.assertIn("\nok   the policy helper answers\n", said)
            self.assertNotIn("FAIL the policy helper", said)
        self.assertNotIn("rogue mode", self.status_after + self.doctor_after)

    def test_dispatch_refuses_inside_it(self):
        self.assertEqual(self.part("dispatch").strip(), "suede: `suede dispatch` does not run inside rogue mode. Nothing "
                         "was changed. Run it from a normal session or terminal.")

    def test_the_git_hooks_stand_down_for_its_git_and_only_for_it(self):
        self.assertEqual(self.part("hooks").splitlines(), ["pre-commit=0", "pre-push=0"])
        for line in ("gitleaks ran", "pre-commit=7", "pre-push=1",
                     "suede: direct pushes to main are blocked. Push a task branch and open a PR (suede pr)."):
            self.assertIn(line, self.hooks_outside.splitlines())

    def test_in_bypass_mode_a_merge_through_a_pipe_is_refused(self):
        said = self.merging.splitlines()
        self.assertEqual(json.loads(said[2])[-2:], ["--permission-mode", "bypassPermissions"])
        self.assertIn("Blocked by Suede: in a rogue-mode session a merge needs the person's yes", said[3])
        self.assertIn("Claude Code asks them: `gh pr merge 5`. Or they paste that line", said[3])
        self.assertEqual(said[-2:], ["claude: the hook refused `echo 'gh pr merge 5' | bash`", "Rogue mode is closed."])
        self.assertNotIn("gh ran", self.merging)

    def test_in_bypass_mode_a_plain_merge_waits_for_the_persons_yes(self):
        asked = "claude: asked the person before `%s` (the rule Bash(gh pr merge *) and the hook merges): " % self.plain
        self.assertIn("claude: ask rules %s\n" % json.dumps(passes.MERGE_ASK), self.said_yes)
        self.assertIn(asked + "yes\ngh ran: pr merge 5 --repo a/b --squash\n", self.said_yes)
        self.assertIn(asked + "no\nclaude: `%s` did not run\n" % self.plain, self.said_no)
        self.assertNotIn("gh ran", self.said_no)

    def test_a_normal_session_has_no_such_rule_and_keeps_its_guard(self):
        said = self.run_program(["claude"], self.plain, STAND_IN_RULES="1", STAND_IN_ANSWER="yes")
        self.assertNotIn("gh pr merge", said.splitlines()[1])
        self.assertIn("merges go through `suede merge`", said)
        self.assertNotIn("gh ran", said)

    def test_a_search_for_merges_runs(self):
        self.assertIn("gh ran: pr list --search merge\n", self.reading)

    def test_the_ledger_has_each_opening_and_close(self):
        kinds = [event["event"] for event in self.events]
        self.assertEqual(kinds, ["rogue_opened", "rogue_closed"] * 5)
        for opened, closed in zip(self.events[0::2], self.events[1::2]):
            self.assertEqual((opened["folder"], closed["folder"]), (self.work, self.work))
            self.assertEqual((closed["pid"], closed["began"]), (opened["pid"], opened["began"]))
            self.assertGreaterEqual(closed["seconds"], 0)
            self.assertNotIn("unseen", closed)
