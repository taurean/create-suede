"""Git with a remote that is slow, silent, unknown or refuses: what is said, how soon, and what still finishes."""
import http.server
import os
import socket
import threading
import unittest
from unittest import mock

from suede import cli, git_access, lib
from tests.slow import slow
from tests.test_increments import ScratchRepo, git, output_of

UNKNOWN_HOST = "https://no-such-host.invalid/o/demo.git"


class RefusingServer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="demo"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_):
        pass


class RemoteTest(unittest.TestCase):
    """Remotes that fail, each at an address of its own on this machine."""

    def setUp(self):
        super().setUp()
        directly = mock.patch.dict(os.environ, dict.fromkeys(("no_proxy", "NO_PROXY"),
                                                              "127.0.0.1,.invalid"))
        directly.start()
        self.addCleanup(directly.stop)

    def silent_remote(self):
        """It accepts the connection and never answers."""
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        return "http://127.0.0.1:%d/o/demo.git" % server.getsockname()[1]

    def refusing_remote(self):
        """It lets nobody in."""
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RefusingServer)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return "http://127.0.0.1:%d/o/demo.git" % server.server_port

    @staticmethod
    def impatient(**limits):
        return mock.patch.multiple(git_access, **(limits or {"ANSWER_SECONDS": 0.2}))


class FailureTest(RemoteTest, ScratchRepo):
    def failure(self, address, *args):
        git(self.repo, "remote", "set-url", "origin", address)
        with self.assertRaises(git_access.Failure) as raised:
            git_access.run(list(args) or ["fetch", "origin", "main"], self.repo)
        return str(raised.exception)

    def test_a_remote_that_never_answers(self):
        address = self.silent_remote()
        with self.impatient():
            said = self.failure(address)
        self.assertRegex(said, r"^`git fetch` failed with origin \(%s, over http\): no answer for \d+ seconds\n"
                         % address)
        self.assertIn("Git said nothing.", said)

    def test_a_host_that_does_not_exist(self):
        said = self.failure(UNKNOWN_HOST)
        self.assertTrue(said.startswith("`git fetch` failed with origin (%s, over https): unknown host\nGit said:\n"
                                        "fatal: unable to access" % UNKNOWN_HOST), said)

    def test_a_remote_that_refuses_the_login_does_not_ask_for_one(self):
        address = self.refusing_remote()
        for args in (["fetch", "origin", "main"], ["push", "origin", "main"]):
            said = self.failure(address, *args)
            self.assertIn("`git %s` failed with origin (%s, over http): login refused\nGit said:\n"
                          % (args[0], address), said)
            self.assertIn("terminal prompts disabled", said)

    def test_a_folder_that_is_gone(self):
        self.assertIn("(/no/such/demo.git, over file): no such repository", self.failure("/no/such/demo.git"))

    def test_a_password_in_the_address_is_not_shown(self):
        said = self.failure(self.refusing_remote().replace("http://", "http://me:p@ss@"))
        self.assertIn("(http://127.0.0.1:", said)
        self.assertNotIn("ss@", said)
        self.assertNotIn("me:", said)

    def test_a_rejected_push_shows_gits_reason_and_blames_no_connection(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        self.commit(self.repo, "here")
        said = self.failure(self.origin, "push", "origin", "main")
        self.assertIn("failed with origin (%s, over file)\nGit said:\n" % self.origin, said)
        self.assertIn("[rejected]", said)

    def test_the_owners_ssh_command_is_kept_and_asks_nothing(self):
        asked = os.path.join(os.path.dirname(self.repo), "asked")
        ssh = os.path.join(os.path.dirname(self.repo), "own-ssh")
        with open(ssh, "w") as handle:
            handle.write('#!/bin/sh\necho "$*" >> "%s"\necho "git@example.com: Permission denied (publickey)." >&2\n'
                         'exit 255\n' % asked)
        os.chmod(ssh, 0o755)
        for environment, setting in (({"GIT_SSH_COMMAND": ssh + " -i mine"}, ""),
                                     ({"GIT_SSH_COMMAND": ""}, ssh + " -i mine"),
                                     ({"GIT_SSH_COMMAND": "", "GIT_SSH": ssh}, "")):
            git(self.repo, "config", "core.sshCommand", setting)
            with mock.patch.dict(os.environ, environment):
                said = self.failure("git@example.com:o/demo.git")
            self.assertIn("(git@example.com:o/demo.git, over ssh): login refused", said)
        with open(asked) as handle:  # git first asks an ssh it does not know which kind it is, with -G
            first, second, third = [line for line in handle.read().splitlines() if "-G" not in line]
        self.assertTrue(first.startswith("-i mine -o BatchMode=yes -o ConnectTimeout="), first)
        self.assertEqual(first, second)
        self.assertTrue(third.startswith("-o BatchMode=yes"), third)

    def test_a_silent_ssh_says_that_a_key_may_wait_for_approval(self):
        with self.impatient(), mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "sleep 30;"}):
            said = self.failure("git@example.com:o/demo.git")
        self.assertRegex(said, r"over ssh\): no answer for \d+ seconds; a key or its agent may be waiting for your "
                               r"approval")


class CauseTest(unittest.TestCase):
    def test_what_git_says_names_the_cause(self):
        for said, cause in (
                ("ssh: Could not resolve hostname git.example: nodename nor servname provided", "unknown host"),
                ("fatal: unable to access 'https://x/': Failed to connect to x port 443 after 3 ms", "cannot connect"),
                ("ssh: connect to host example.com port 22: Connection refused", "cannot connect"),
                ("Connection timed out during banner exchange", "no answer"),
                ("remote: Permission to o/demo.git denied to someone.", "login refused"),
                ("knot: you aren't authorized to push to this repository.", "login refused"),
                ("fatal: unable to access 'https://x/': The requested URL returned error: 403", "login refused"),
                ("ERROR: Repository not found.\nfatal: Could not read from remote repository.", "no such repository"),
                ("fatal: repository 'https://github.com/o/nope.git/' not found", "no such repository")):
            self.assertEqual(git_access.cause_of(said), cause, said)
        self.assertIn("connect to it once with `ssh`", git_access.cause_of("Host key verification failed."))
        self.assertIsNone(git_access.cause_of("fatal: couldn't find remote ref worktree-list"))


class PatienceTest(ScratchRepo):
    """Origin is a folder whose `upload-pack` or hook takes its time."""

    def upload_pack(self, script):
        path = os.path.join(os.path.dirname(self.repo), "upload-pack")
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n" + script)
        os.chmod(path, 0o755)
        git(self.repo, "config", "remote.origin.uploadpack", path)

    @slow("a real fetch, piece by piece")
    def test_a_slow_fetch_that_moves_finishes(self):
        """A second passes for each 3 kB, so all of it takes longer than a remote may be silent. Git takes in 64 kB
        at a time, and shows its progress at each new percent of the files."""
        for number in range(100):
            with open(os.path.join(self.worktree, "%d.bin" % number), "wb") as handle:
                handle.write(os.urandom(9000))
        git(self.worktree, "add", "-A")
        git(self.worktree, "commit", "-q", "-m", "photos")
        pushed = git(self.worktree, "rev-parse", "HEAD")
        git(self.worktree, "push", "-q", "origin", "worktree-list")
        self.repo = os.path.join(os.path.dirname(self.repo), "clone")
        git(self.origin, "clone", "-q", "--no-local", "--single-branch", self.origin, self.repo)
        arrived = os.path.join(os.path.dirname(self.repo), "arrived")
        open(arrived, "w").close()
        self.upload_pack('git upload-pack "$@" | python3 -c "\n'
                         'import os, time\n'
                         'while True:\n'
                         '    piece = os.read(0, 30000)\n'
                         '    if not piece: break\n'
                         '    os.write(1, piece)\n'
                         '    time.sleep(0.01)\n'
                         '    open(\'%s\', \'a\').write(\'.\' * len(piece))\n"\n' % arrived)

        def clock():
            return os.path.getsize(arrived) / 3000

        with mock.patch.object(git_access, "monotonic", clock):
            git_access.run(["fetch", "origin", "worktree-list"], self.repo)
        self.assertGreater(clock(), 2 * git_access.STALL_SECONDS)
        self.assertEqual(git(self.repo, "rev-parse", "FETCH_HEAD"), pushed)

    def test_a_transfer_that_stalls_is_stopped_with_all_that_git_started(self):
        self.commit(self.repo, "news")
        git(self.repo, "push", "-q", "origin", "main")
        alive = os.path.join(os.path.dirname(self.repo), "alive")
        self.upload_pack('echo $$ > "%s"\ngit upload-pack "$@" | head -c 400\nexec sleep 30\n' % alive)
        with mock.patch.multiple(git_access, STALL_SECONDS=0.1, ANSWER_SECONDS=5), \
                self.assertRaises(git_access.Failure) as raised:
            git_access.run(["fetch", "origin", "main"], self.repo)
        self.assertIn("over file): no answer for", str(raised.exception))
        with open(alive) as handle, self.assertRaises(ProcessLookupError):
            os.kill(int(handle.read()), 0)

    def helper_of_a_stalled_fetch(self, on_stop):
        """Its process id, once the fetch was given up. `on_stop` is what it does when it is told to stop."""
        started = os.path.join(os.path.dirname(self.repo), "started")
        self.upload_pack('sh -c \'trap "%s" TERM; echo $$ > "%s"; for _ in $(seq 3000); do sleep 0.01; done\' &\n'
                         'while [ ! -s "%s" ]; do sleep 0.01; done\n'
                         'git upload-pack "$@" | head -c 100\nexec sleep 30\n' % (on_stop, started, started))
        with mock.patch.multiple(git_access, STALL_SECONDS=0.05, ANSWER_SECONDS=5), \
                self.assertRaises(git_access.Failure):
            git_access.run(["fetch", "origin", "main"], self.repo)
        with open(started) as handle:
            return int(handle.read())

    def test_a_helper_that_tidies_up_after_git_has_ended_is_waited_for(self):
        tidied = os.path.join(os.path.dirname(self.repo), "tidied")
        helper = self.helper_of_a_stalled_fetch("sleep 0.05; touch %s; exit" % tidied)
        self.assertTrue(os.path.exists(tidied), "the fetch was over before its helper had tidied up")
        self.assertRaises(ProcessLookupError, os.kill, helper, 0)

    def test_a_helper_that_does_not_stop_when_told_to_is_killed(self):
        with mock.patch.object(git_access, "STOPPING_SECONDS", 0.05):
            helper = self.helper_of_a_stalled_fetch("")
        self.assertRaises(ProcessLookupError, os.kill, helper, 0)

    def test_a_hook_that_is_silent_for_longer_does_not_stop_the_push(self):
        hook = os.path.join(self.repo, ".git", "hooks", "pre-push")
        running, ends = hook + ".running", hook + ".ends"
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as handle:
            handle.write('#!/bin/sh\ntouch "%s"\nwhile [ ! -e "%s" ]; do sleep 0.01; done\n' % (running, ends))
        os.chmod(hook, 0o755)
        looks = []

        def monotonic():
            """While the hook runs, two minutes have passed since anything moved."""
            if not os.path.exists(running):
                return 0
            if len(looks) > 3:
                open(ends, "w").close()
                return 0
            looks.append(running)
            return 120

        pushed = self.commit(self.worktree, "increment two")
        with mock.patch.object(git_access, "monotonic", monotonic):
            git_access.run(["push", "origin", "worktree-list"], self.worktree)
        self.assertEqual(len(looks), 4)
        self.assertEqual(git(self.origin, "rev-parse", "worktree-list"), pushed)


class TimeoutTest(unittest.TestCase):
    def test_what_a_command_printed_before_its_time_was_up_is_text(self):
        code, output = lib.run(["sh", "-c", "echo caf\u00e9; exec sleep 5"], timeout=0.2)
        self.assertEqual((code, output), (lib.TIMED_OUT, "caf\u00e9\n\ntimed out after 0.2s"))


class CommandTest(RemoteTest, ScratchRepo):
    """`suede fetch` and `suede dispatch` with the three remotes."""

    def failing_remotes(self):
        return ((self.silent_remote(), "no answer for"), (UNKNOWN_HOST, "unknown host"),
                (self.refusing_remote(), "login refused"))

    def refusal(self, *argv):
        with self.assertRaises(SystemExit) as stopped:
            output_of(cli.main, list(argv))
        return str(stopped.exception)

    def test_fetch_names_the_remote_the_protocol_and_the_cause(self):
        for address, cause in self.failing_remotes():
            git(self.repo, "remote", "set-url", "origin", address)
            with self.impatient(**({"ANSWER_SECONDS": 0.1} if "no answer" in cause else {"ANSWER_SECONDS": 12})):
                said = self.refusal("fetch")
            self.assertRegex(said, r"^suede: `git fetch` failed with origin \(%s, over https?\): %s" % (address, cause))

    def test_fetch_says_what_came_in(self):
        other = os.path.join(os.path.dirname(self.repo), "other")
        git(self.repo, "clone", "-q", self.origin, other)
        git(other, "config", "user.email", "test@example.com")
        git(other, "config", "user.name", "Test")
        self.commit(other, "news")
        git(other, "push", "-q", "origin", "main")
        shown = output_of(cli.main, ["fetch"])
        self.assertRegex(shown, r"^From .*origin\n +[0-9a-f]+\.\.[0-9a-f]+ +main +-> origin/main\n$")
        self.assertEqual(output_of(cli.main, ["fetch"]), "fetched\n")

    def assert_dispatch_leaves_nothing(self, address, *dispatches):
        """Runs `suede dispatch` for each (task, role and flags) with `origin` at the address; returns its refusals."""
        git(self.repo, "remote", "set-url", "origin", address)
        before = self.kept()
        refusals = [self.refusal("dispatch", "--repo", self.repo, "--task", task, "--tier", "R0", "--size", "S",
                                 "--brief", self.brief, "--role", *role) for task, role in dispatches]
        self.assertEqual(self.kept(), before)
        self.assertFalse(os.path.exists(self.claude_log))
        for said in refusals:
            self.assertIn("no session started: `git ls-remote` failed with origin (%s, over " % address, said)
        return refusals

    def kept(self):
        return git(self.repo, "worktree", "list"), git(self.repo, "branch", "--list"), lib.read_state("tasks")

    def test_a_dispatch_says_why_and_leaves_nothing_behind(self):
        for address, cause in self.failing_remotes():
            with self.subTest(cause=cause), self.impatient(ANSWER_SECONDS=0.1 if "no answer" in cause else 12):
                (said,) = self.assert_dispatch_leaves_nothing(address, ("fresh", ["build"]))
                self.assertIn("): " + cause, said)

    def test_every_role_checks_the_remote_first(self):
        self.record("demo-list-1")
        self.assert_dispatch_leaves_nothing(
            "/no/such/demo.git", ("list", ["build", "--fix-round"]), ("list", ["review"]), ("list", ["test"]),
            ("fresh", ["build", "--cloud"]))


if __name__ == "__main__":
    unittest.main()
