"""What CI runs for a project on Tangled: the steps of the workflow that `suede init` installs there."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest

from suede import cli, lib
from tests.tangled import commit, git

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES = os.path.join(lib.SOURCE_ROOT, "templates")
GITLEAKS = "gitleaks_8.30.1_linux_x64.tar.gz", "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
NODE = "node-v24.22.0-linux-x64.tar.xz", "cc2f601cee82d9a5a233302fe307abc600727035fd7d2c3a3571755989e95008"
OWN_NODE = "node-v22.24.0-linux-x64.tar.xz"

# Downloads from a folder instead of the network, and keeps a list of what was asked for.
CURL = """#!/bin/bash
for word in "$@"; do
  [ "$before" = -o ] && exec > "$word"
  before="$word"
done
echo "$before" >> "$DOWNLOADS/asked"
cat "$DOWNLOADS/${before##*/}"
"""
FAKE_GITLEAKS = """#!/bin/bash
printf '%s\\n' "$@" > "$HOME/scanned"
[ ! -e "$HOME/leaks" ]
"""
STARTS = '#!/bin/bash\nexec %s "$@"\n'
SAYS = "#!/bin/bash\necho %s\n"
# A Node whose npm and corepack put a pnpm where the real ones do.
NPM = """#!/bin/bash
[ "$1 $2" = "install --global" ] || exit 1
if [ "$3" = --prefix ]; then
  mkdir -p "$4/bin"
  cp -P "${0%/*}/node" "$4/bin/pnpm"
fi
"""
COREPACK = """#!/bin/bash
[ "$1" = enable ] && cp -P "${0%/*}/node" "${0%/*}/pnpm"
"""


def workflow():
    with open(os.path.join(TEMPLATES, "tangled-ci.yml")) as handle:
        return handle.read()


def command(name):
    """What the step runs."""
    return textwrap.dedent(re.search(r"- name: %s\n    command: \|\n((?:      .*\n|\n)+)" % name, workflow()).group(1))


def sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def pack(path, programs):
    """An archive with links to these programs, by their path in it."""
    with tarfile.open(path, "w:" + path.rsplit(".", 1)[1]) as archive:
        for name, program in programs.items():
            entry = tarfile.TarInfo(name)
            entry.type, entry.linkname = tarfile.SYMTYPE, program
            archive.addfile(entry)


def write_program(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    os.chmod(path, 0o755)


class WorkflowTest(unittest.TestCase):
    """The steps, run one after the other as a spindle does: `bash -c` in the checkout, each with a new environment."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = os.path.realpath(temp.name)
        cls.programs, cls.downloads = os.path.join(cls.folder, "bin"), os.path.join(cls.folder, "downloads")
        os.mkdir(cls.downloads)
        real_git = shutil.which("git")
        if sys.platform == "darwin":
            # The Mac's own cannot check a list, and its git looks for the real one each time.
            cls.program("sha256sum", STARTS % "shasum -a 256")
            real_git = os.path.join(git(cls.folder, "--exec-path"), "git")
        # One by one, because an npm may be beside them, and a setup.sh must never reach a real one.
        cls.program("git", STARTS % real_git)
        cls.program("python3", STARTS % sys.executable)
        cls.program("curl", CURL)
        pack(os.path.join(cls.downloads, GITLEAKS[0]), {"gitleaks": cls.program("stand-ins/gitleaks", FAKE_GITLEAKS)})
        npm, corepack = cls.program("stand-ins/npm", NPM), cls.program("stand-ins/corepack", COREPACK)
        for archive, version in ((NODE[0], "v24"), (OWN_NODE, "v22")):
            inside = archive[:-len(".tar.xz")] + "/bin/"
            pack(os.path.join(cls.downloads, archive), {
                inside + "node": cls.program("stand-ins/" + version, SAYS % version), inside + "npm": npm,
                inside + "corepack": corepack})
        cls.checksums = {name: sha256(os.path.join(cls.downloads, name)) for name in (GITLEAKS[0], NODE[0])}

    @classmethod
    def program(cls, name, text):
        """Its path, after a first start, which takes a Mac a tenth of a second."""
        path = os.path.join(cls.programs, name)
        write_program(path, text)
        subprocess.run([path], cwd=cls.folder, env={"HOME": cls.folder, "DOWNLOADS": cls.downloads},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return path

    def setUp(self):
        self.home = tempfile.mkdtemp(dir=self.folder)
        self.run_in = os.path.join(self.home, "repo")
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(self.downloads, "asked"))

    def project(self, setup=None, **files):
        """A checkout with this `.suede/setup.sh`, whose checks only say which pnpm and node they find."""
        os.mkdir(self.run_in)
        self.event = {}
        for name, text in files.items():
            write_program(os.path.join(self.run_in, name.replace("_", ".")), text)
        write_program(os.path.join(self.run_in, ".suede", "checks.py"),
                      "import os, subprocess\nsubprocess.run('command -v pnpm && pnpm; node', shell=True, check=True)\n"
                      "print(os.environ.get('GREETING'))\n")
        if setup:
            write_program(os.path.join(self.run_in, ".suede", "setup.sh"), setup)

    def step(self, name, passes=True, checksums=None):
        """What the step prints, once it ended as it should."""
        text = command(name)
        for archive, checksum in (GITLEAKS, NODE):
            self.assertIn(checksum, workflow())
            text = text.replace(checksum, (checksums or self.checksums)[archive])
        env = dict({name: text for name, text in os.environ.items() if name.startswith("GIT_CONFIG_")},
                   HOME=self.home, PATH=self.programs + ":/usr/bin:/bin:/usr/sbin:/sbin",
                   DOWNLOADS=self.downloads, **self.event)
        ended = subprocess.run(["bash", "-c", text], cwd=self.run_in, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(ended.returncode == 0, passes, ended.stdout)
        return ended.stdout

    def asked_for(self):
        asked = lib.read_if_there(os.path.join(self.downloads, "asked")) or ""
        return [os.path.basename(address) for address in asked.splitlines()]

    def scanned(self):
        """The commits that gitleaks was to read."""
        said = self.read("scanned").splitlines()
        return git(self.run_in, "log", "--format=%s", *said[-1][len("--log-opts="):].split()).splitlines()

    def read(self, name):
        return lib.read_if_there(os.path.join(self.home, name))


class HistoryTest(WorkflowTest):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.origin = os.path.join(cls.folder, "origin")
        git(cls.folder, "init", "-q", "-b", "main", cls.origin)
        for setting, text in (("uploadpack.allowAnySHA1InWant", "true"), ("user.name", "Ada"),
                              ("user.email", "ada@example.com")):
            git(cls.origin, "config", setting, text)
        commit(cls.origin, "one")
        cls.pushed = cls.cloned(commit(cls.origin, "two"))
        git(cls.origin, "switch", "-q", "-c", "task")
        commit(cls.origin, "three")
        cls.submitted = cls.cloned(commit(cls.origin, "four"))

    @classmethod
    def cloned(cls, sha):
        """What the spindle's own clone step makes, the only one with a token. The folder has the commit's name."""
        depth, folder = re.search(r"^clone:\n  depth: (\d+)$", workflow(), re.MULTILINE).group(1), \
            os.path.join(cls.folder, sha)
        git(cls.folder, "init", "-q", folder)
        git(folder, "remote", "add", "origin", "file://" + cls.origin)
        git(folder, "fetch", "-q", "--depth=" + depth, "origin", sha)
        git(folder, "checkout", "-q", "FETCH_HEAD")
        return sha

    def pull_request(self, private=False):
        shutil.copytree(os.path.join(self.folder, self.submitted), self.run_in)
        if private:
            self.lose_origin()
        self.event = {"TANGLED_PIPELINE_KIND": "pull_request", "TANGLED_REF_NAME": "task",
                      "TANGLED_PR_TARGET_BRANCH": "main"}

    def push(self):
        shutil.copytree(os.path.join(self.folder, self.pushed), self.run_in)
        self.lose_origin()
        self.event = {"TANGLED_PIPELINE_KIND": "push", "TANGLED_REF_NAME": "main"}

    def lose_origin(self):
        git(self.run_in, "remote", "set-url", "origin", "file://%s/not-for-you" % self.folder)

    def test_a_pull_request_has_the_whole_history_and_the_base_and_its_own_commits_are_scanned(self):
        self.pull_request()
        self.assertEqual(self.step("Base branch"), "")
        self.assertEqual(git(self.run_in, "log", "--format=%s", "origin/main..HEAD"), "Add four\nAdd three")
        self.assertEqual(git(self.run_in, "rev-list", "--count", "HEAD"), "4")
        self.step("Secret scan")
        self.assertEqual(self.scanned(), ["Add four", "Add three"])

    def test_a_private_repository_says_that_its_base_is_missing_and_every_commit_is_scanned(self):
        self.pull_request(private=True)
        said = self.step("Base branch")
        self.assertEqual(len(said.splitlines()), 1, said)
        self.assertIn("main cannot be fetched", said)
        self.step("Secret scan")
        self.assertEqual(self.scanned(), ["Add four", "Add three", "Add two", "Add one"])

    def test_a_push_is_its_own_base_without_a_fetch_and_its_newest_commit_is_scanned(self):
        self.push()
        self.assertEqual(self.step("Base branch"), "")
        self.assertEqual(git(self.run_in, "rev-parse", "origin/main"), self.pushed)
        self.step("Secret scan")
        self.assertEqual(self.scanned(), ["Add two"])

    def test_a_secret_fails_the_scan(self):
        self.push()
        write_program(os.path.join(self.home, "leaks"), "")
        self.step("Secret scan", passes=False)

    def test_a_download_that_is_not_the_known_one_never_runs(self):
        self.push()
        another = dict.fromkeys(self.checksums, "0" * 64)
        self.step("Secret scan", passes=False, checksums=another)
        self.assertIsNone(self.read("scanned"))
        write_program(os.path.join(self.run_in, "package.json"), "{}")
        write_program(os.path.join(self.run_in, ".suede", "setup.sh"), "#!/bin/sh\necho ran\n")
        self.assertNotIn("ran", self.step("Project setup", passes=False, checksums=another))


class SetupTest(WorkflowTest):
    """A `.suede/setup.sh` that was written for a GitHub runner."""

    def checks_after(self, setup, **files):
        self.project(setup, package_json="{}", **files)
        self.step("Project setup")
        return self.step("Suede checks").splitlines()

    def test_one_that_brings_its_own_node_and_pnpm_has_them_in_the_checks(self):
        found, pnpm, node, _ = self.checks_after("""#!/bin/sh
set -eu
node=node-v22.24.0-linux-x64
curl -fsSL "https://nodejs.org/dist/v22.24.0/$node.tar.xz" | tar -xJ -C "$RUNNER_TEMP"
echo "$RUNNER_TEMP/$node/bin" >> "$GITHUB_PATH"
PATH="$RUNNER_TEMP/$node/bin:$PATH"
prefix="$RUNNER_TEMP/pnpm"
npm install --global --prefix "$prefix" pnpm@11.13.0
echo "$prefix/bin" >> "$GITHUB_PATH"
PATH="$prefix/bin:$PATH"
pnpm install --frozen-lockfile
""")
        self.assertTrue(found.endswith("/pnpm/bin/pnpm"), found)
        self.assertEqual((pnpm, node), ("v22", "v22"))

    def test_one_that_counts_on_the_runners_corepack_finds_it(self):
        said = self.checks_after("#!/bin/sh\nset -e\ncorepack enable; pnpm install --frozen-lockfile\n")
        self.assertEqual(said[1:3], ["v24", "v24"])

    def test_one_that_installs_its_own_corepack_can(self):
        said = self.checks_after("""#!/bin/bash
set -e
cd "$GITHUB_WORKSPACE"
test -f package.json
npm install --global corepack
corepack enable pnpm
pnpm install --frozen-lockfile
""")
        self.assertEqual(said[1:3], ["v24", "v24"])

    def test_the_folder_it_named_last_comes_first(self):
        found = self.checks_after("""#!/bin/sh
for name in first last; do
  mkdir "$RUNNER_TEMP/$name"
  echo "echo $name" > "$RUNNER_TEMP/$name/pnpm"
  chmod +x "$RUNNER_TEMP/$name/pnpm"
  echo "$RUNNER_TEMP/$name" >> "$GITHUB_PATH"
done
""")
        self.assertEqual(found[1], "last")

    def test_a_variable_it_sets_reaches_the_checks_as_it_is(self):
        said = self.checks_after("""#!/bin/sh
corepack enable
echo 'GREETING=good "day" to $you = all' >> "$GITHUB_ENV"
""")
        self.assertEqual(said[-1], 'good "day" to $you = all')

    def test_it_runs_as_the_program_it_is(self):
        self.project("#!/usr/bin/env python3\nprint('from', 'Python')\n")
        self.assertIn("from Python\n", self.step("Project setup"))

    def test_one_that_fails_stops_the_run(self):
        self.project("#!/bin/sh\nexit 3\n")
        self.step("Project setup", passes=False)

    def test_a_project_without_a_package_json_or_a_setup_downloads_nothing(self):
        self.project()
        write_program(os.path.join(self.run_in, ".suede", "checks.py"), "print('checked')\n")
        self.step("Project setup")
        self.assertEqual((self.step("Suede checks"), self.asked_for()), ("checked\n", []))

    def test_checks_that_fail_fail_the_run(self):
        self.project()
        write_program(os.path.join(self.run_in, ".suede", "checks.py"), "raise SystemExit(1)\n")
        self.step("Project setup")
        self.step("Suede checks", passes=False)


class OwnWorkflowTest(unittest.TestCase):
    def test_this_repository_has_what_init_installs(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "suede.json"), "w") as handle:
                json.dump({"protected_branches": ["main"]}, handle)
            with contextlib.redirect_stdout(io.StringIO()):
                cli.install_tangled_files(folder, TEMPLATES, overwrite=True)
            path = os.path.join(".tangled", "workflows", "suede-ci.yml")
            self.assertEqual(lib.read_if_there(os.path.join(ROOT, path)), lib.read_if_there(os.path.join(folder, path)))


if __name__ == "__main__":
    unittest.main()
