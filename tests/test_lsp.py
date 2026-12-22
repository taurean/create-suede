import json
import os
import shutil
import tempfile
import types
import unittest
from unittest import mock

from suede import cli, host, installation, lsp
from tests.test_increments import ScratchRepo, git, output_of

PYRIGHT = {"pyright": {"command": "pyright-langserver", "args": ["--stdio"],
                       "extensionToLanguage": {".py": "python", ".pyi": "python"}}}
TYPESCRIPT = {"typescript": {"command": "typescript-language-server", "args": ["--stdio"],
                             "extensionToLanguage": {".ts": "typescript", ".tsx": "typescriptreact",
                                                     ".js": "javascript", ".jsx": "javascriptreact"}}}
SWIFT = {"sourcekit-lsp": {"command": "sourcekit-lsp", "extensionToLanguage": {".swift": "swift"}}}
MARKETPLACE = {"name": "claude-plugins-official", "plugins": [
    {"name": "pyright-lsp", "source": "./plugins/pyright-lsp", "lspServers": PYRIGHT},
    {"name": "typescript-lsp", "source": "./plugins/typescript-lsp", "lspServers": TYPESCRIPT},
    {"name": "swift-lsp", "source": "./plugins/swift-lsp", "lspServers": SWIFT},
    {"name": "liquid-lsp", "source": {"source": "git-subdir", "url": "https://example.com/liquid.git"},
     "lspServers": None},
    {"name": "commit-commands", "source": "./plugins/commit-commands"},
]}


class PluginHome(unittest.TestCase):
    """A fake ~/.claude: plugins installed into their own dirs, user settings, the official marketplace file,
    and a PATH holding only the language-server binaries a test puts on it."""

    def make_home(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        self.installed_file = os.path.join(self.home, "installed_plugins.json")
        self.settings_file = os.path.join(self.home, "settings.json")
        self.marketplace_file = os.path.join(self.home, "marketplace.json")
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        self.write(self.marketplace_file, MARKETPLACE)
        for module, name, value in ((installation, "INSTALLED_PLUGINS", self.installed_file),
                                    (installation, "USER_SETTINGS", self.settings_file),
                                    (cli, "OFFICIAL_MARKETPLACE", self.marketplace_file)):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(data if isinstance(data, str) else json.dumps(data))

    def install(self, key, manifest_servers=None, lsp_json=None, extra_files=None):
        root = os.path.join(self.home, "cache", key.replace("@", "-"))
        manifest = {"name": key.split("@")[0], "version": "1.0.0"}
        if manifest_servers is not None:
            manifest["lspServers"] = manifest_servers
        self.write(os.path.join(root, ".claude-plugin", "plugin.json"), manifest)
        if lsp_json is not None:
            self.write(os.path.join(root, ".lsp.json"), lsp_json)
        for name, data in (extra_files or {}).items():
            self.write(os.path.join(root, name), data)
        installed = json.load(open(self.installed_file)) if os.path.exists(self.installed_file) else {
            "version": 2, "plugins": {}}
        installed["plugins"][key] = [{"scope": "user", "installPath": root, "version": "1.0.0"}]
        self.write(self.installed_file, installed)
        return root

    def switch_off(self, key):
        self.write(self.settings_file, {"enabledPlugins": {key: False}})

    def doctor_lines(self):
        return lsp.doctor_lines(self.installed_file, self.settings_file)

    def on_path(self, *binaries):
        for name in binaries:
            path = os.path.join(self.bin, name)
            self.write(path, "#!/bin/sh\n")
            os.chmod(path, 0o755)


class DoctorLinesTest(PluginHome):
    def setUp(self):
        self.make_home()
        env = mock.patch.dict(os.environ, {"PATH": self.bin})
        env.start()
        self.addCleanup(env.stop)

    def test_an_installed_server_on_path_is_ok(self):
        self.install("pyright-lsp@claude-plugins-official", PYRIGHT)
        self.on_path("pyright-langserver")
        self.assertEqual(self.doctor_lines(), ["ok   pyright-lsp: pyright-langserver on PATH"])

    def test_an_installed_server_missing_from_path_warns(self):
        self.install("typescript-lsp@claude-plugins-official", TYPESCRIPT)
        self.assertEqual(self.doctor_lines(), ["warn typescript-lsp: typescript-language-server not on PATH"])

    def test_no_lsp_plugins_prints_no_lines(self):
        self.install("suede@suede-home")
        self.assertEqual(self.doctor_lines(), [])

    def test_no_installed_plugins_file_prints_no_lines(self):
        self.assertEqual(self.doctor_lines(), [])

    def test_servers_only_in_lsp_json_are_checked(self):
        self.install("liquid-lsp@claude-plugins-official",
                     lsp_json={"liquid": {"command": "theme-check-language-server",
                                          "extensionToLanguage": {".liquid": "liquid"}}})
        self.assertEqual(self.doctor_lines(), ["warn liquid-lsp: theme-check-language-server not on PATH"])

    def test_servers_in_a_json_file_the_manifest_names_are_checked(self):
        self.install("gopls-lsp@other", "./lsp/servers.json",
                     extra_files={"lsp/servers.json": {"gopls": {"command": "gopls"}}})
        self.assertEqual(self.doctor_lines(), ["warn gopls-lsp: gopls not on PATH"])

    def test_an_array_of_inline_maps_and_paths_is_checked(self):
        self.install("multi-lsp@other", [{"one": {"command": "one-server"}}, "./two.json"],
                     extra_files={"two.json": {"two": {"command": "two-server"}}})
        self.on_path("two-server")
        self.assertEqual(self.doctor_lines(), ["warn multi-lsp: one-server not on PATH",
                                                  "ok   multi-lsp: two-server on PATH"])

    def test_a_manifest_server_replaces_the_lsp_json_server_of_the_same_name(self):
        self.install("pyright-lsp@claude-plugins-official", PYRIGHT,
                     lsp_json={"pyright": {"command": "old-pyright"}})
        self.on_path("pyright-langserver")
        self.assertEqual(self.doctor_lines(), ["ok   pyright-lsp: pyright-langserver on PATH"])

    def test_a_switched_off_plugin_is_not_checked(self):
        self.install("typescript-lsp@claude-plugins-official", TYPESCRIPT)
        self.switch_off("typescript-lsp@claude-plugins-official")
        self.assertEqual(self.doctor_lines(), [])

    def test_malformed_files_print_no_lines_and_no_traceback(self):
        root = self.install("pyright-lsp@claude-plugins-official", PYRIGHT)
        self.write(os.path.join(root, ".claude-plugin", "plugin.json"), "{not json")
        self.write(self.settings_file, "{not json")
        self.assertEqual(self.doctor_lines(), [])
        self.write(self.installed_file, "[1, 2")
        self.assertEqual(self.doctor_lines(), [])


class DoctorExitTest(PluginHome):
    def setUp(self):
        self.make_home()
        for name, value in (("doctor_checks", lambda: [installation.Check("ok", "all fine")]),
                            ("LOCK_ROOT", installation.SOURCE_ROOT)):
            patcher = mock.patch.object(installation, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {"PATH": self.bin})
        env.start()
        self.addCleanup(env.stop)

    def test_a_missing_language_server_warns_without_failing_doctor(self):
        self.install("typescript-lsp@claude-plugins-official", TYPESCRIPT)
        shown = output_of(installation.cmd_doctor, None)
        self.assertIn("warn typescript-lsp: typescript-language-server not on PATH\n", shown)

    def test_malformed_lsp_files_do_not_fail_doctor(self):
        self.write(self.installed_file, "{not json")
        self.write(self.marketplace_file, "{not json")
        shown = output_of(installation.cmd_doctor, None)
        self.assertIn("ok   all fine", shown)


class WarningsTest(PluginHome):
    def setUp(self):
        self.make_home()
        env = mock.patch.dict(os.environ, {"PATH": self.bin})
        env.start()
        self.addCleanup(env.stop)

    def warnings(self, *files):
        return lsp.dispatch_warnings(list(files), self.marketplace_file, self.installed_file, self.settings_file)

    def test_mixed_repo_warns_only_for_the_plugin_that_is_not_installed(self):
        self.install("pyright-lsp@claude-plugins-official", PYRIGHT)
        self.on_path("pyright-langserver")
        self.assertEqual(self.warnings("app/main.py", "web/index.ts", "web/App.tsx", "README.md"), [
            "warning: typescript-lsp covers typescript, typescriptreact (.ts, .tsx) in this repo but is not "
            "installed and enabled; run `claude plugin install typescript-lsp@claude-plugins-official`"])

    def test_a_swift_app_without_the_plugin_gets_the_install_command(self):
        self.on_path("sourcekit-lsp")
        (line,) = self.warnings("App/ContentView.swift", "App/Model.swift")
        self.assertIn("swift-lsp covers swift (.swift)", line)
        self.assertIn("`claude plugin install swift-lsp@claude-plugins-official`", line)

    def test_an_installed_plugin_without_its_binary_names_the_binary_and_readme(self):
        root = self.install("typescript-lsp@claude-plugins-official", TYPESCRIPT)
        self.assertEqual(self.warnings("src/index.ts"), [
            "warning: typescript-lsp covers typescript (.ts) in this repo but typescript-language-server is not "
            "on PATH; install it, see %s" % os.path.join(root, "README.md")])

    def test_a_switched_off_plugin_counts_as_not_installed(self):
        self.install("pyright-lsp@claude-plugins-official", PYRIGHT)
        self.on_path("pyright-langserver")
        self.switch_off("pyright-lsp@claude-plugins-official")
        (line,) = self.warnings("main.py")
        self.assertIn("`claude plugin install pyright-lsp@claude-plugins-official`", line)

    def test_languages_without_an_official_plugin_give_no_warning(self):
        self.assertEqual(self.warnings("lib/app.ex", "test/app_test.exs", "deploy.sh", "README.md", "ci.yml"), [])

    def test_an_empty_repo_gives_no_warning(self):
        self.assertEqual(self.warnings(), [])

    def test_extensions_match_exactly(self):
        self.assertEqual(self.warnings("notes.PY", "archive.py.bak", "Makefile"), [])

    def test_a_missing_marketplace_file_gives_no_warning(self):
        os.remove(self.marketplace_file)
        self.assertEqual(self.warnings("main.py", "index.ts"), [])

    def test_malformed_files_give_no_warning_and_no_traceback(self):
        self.write(self.marketplace_file, "{not json")
        self.assertEqual(self.warnings("main.py"), [])
        self.write(self.marketplace_file, MARKETPLACE)
        self.write(self.installed_file, "{not json")
        self.write(self.settings_file, "{not json")
        self.assertEqual(len(self.warnings("main.py")), 1)


class DispatchWarningTest(PluginHome, ScratchRepo):
    """Dispatch against a real repo whose tracked files are Python and TypeScript."""

    def setUp(self):
        ScratchRepo.setUp(self)
        self.make_home()
        tools = os.environ["PATH"].split(os.pathsep)[0]
        env = mock.patch.dict(os.environ, {"PATH": os.pathsep.join(
            [tools, self.bin, os.path.dirname(shutil.which("git")), "/bin"])})
        env.start()
        self.addCleanup(env.stop)
        for name in ("app.py", "web/index.ts", "web/App.tsx"):
            self.write(os.path.join(self.repo, name), "\n")
        self.write(os.path.join(self.repo, "untracked.go"), "\n")
        git(self.repo, "add", "app.py", "web")
        git(self.repo, "commit", "-q", "-m", "mixed languages")
        self.install("pyright-lsp@claude-plugins-official", PYRIGHT)
        self.on_path("pyright-langserver")

    def dispatch_as(self, role, cloud=False):
        if role == "test":
            self.record("demo-list-1")
        args = types.SimpleNamespace(repo=self.repo, task="list", tier="R0" if role == "test" else "R1", size="M",
                                     brief=self.brief, role=role, cloud=cloud, force=True, final=False, fixes=None,
                                     issue=None, fix_round=False)
        with mock.patch.object(cli, "pr_ready_for_test", lambda *_args: host.PullRequest(7, "#7")):
            return output_of(cli.cmd_dispatch, args)

    def warning_lines(self, shown):
        return [line for line in shown.splitlines() if line.startswith("warning:")]

    def test_a_review_dispatch_warns_once_per_plugin_and_still_starts(self):
        for _ in range(5):
            shown = self.dispatch_as("review")
            (line,) = self.warning_lines(shown)
            self.assertIn("typescript-lsp covers typescript, typescriptreact (.ts, .tsx)", line)
            self.assertIn("task-id: ", shown)
        self.assertEqual(len(self.claude_calls()), 5)

    def test_a_build_dispatch_warns_and_still_starts(self):
        self.record("demo-list-1")
        shown = self.dispatch_as("build")
        self.assertEqual(len(self.warning_lines(shown)), 1)
        self.assertEqual(len(self.claude_calls()), 1)

    def test_a_file_name_with_accents_still_counts(self):
        self.write(os.path.join(self.repo, "App", "Écran.swift"), "\n")
        git(self.repo, "add", "App")
        git(self.repo, "commit", "-q", "-m", "swift screen")
        shown = self.dispatch_as("review")
        self.assertTrue(any("swift-lsp covers swift (.swift)" in line for line in self.warning_lines(shown)), shown)

    def test_cloud_and_test_dispatches_print_no_lsp_warning(self):
        self.commit(self.worktree, "for the tester")
        self.push()
        self.assertEqual(self.warning_lines(self.dispatch_as("test")), [])
        self.assertEqual(self.warning_lines(self.dispatch_as("review", cloud=True)), [])


if __name__ == "__main__":
    unittest.main()
