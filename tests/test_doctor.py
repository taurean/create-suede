import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from suede import cli

COMPARISON = "locked scripts match this checkout"
PLUGIN = "installed plugin matches this checkout"
SETTINGS = "managed settings match this checkout"
SOURCE_SETTINGS = {"sandbox": {"enabled": True, "network": {"allowLocalBinding": True}},
                   "permissions": {"deny": ["Read(//**/.envrc)"]}}
MACHINE_CHECKS = [
    "safety floor locked (managed settings present)",
    "guard hook installed in managed settings",
    "auto mode is the default",
    "suede plugin installed",
    "gitleaks installed (secret scanning)",
    "gh authenticated",
]


class DoctorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.checkout = os.path.join(tmp.name, "checkout")
        self.locked = os.path.join(tmp.name, "locked")
        self.write_guard("current rules\n")
        os.makedirs(os.path.join(self.checkout, "machine"))
        with open(os.path.join(self.checkout, "machine", "managed-settings.json"), "w") as handle:
            json.dump(SOURCE_SETTINGS, handle)
        shutil.copytree(os.path.join(self.checkout, "plugin", "scripts"), os.path.join(self.locked, "scripts"))
        for target, name, value in (
            (cli, "LOCK_ROOT", self.locked),
            (cli, "MANAGED_SETTINGS", os.path.join(tmp.name, "managed-settings.json")),
            (cli, "USER_SETTINGS", os.path.join(tmp.name, "settings.json")),
            (cli, "INSTALLED_PLUGINS", os.path.join(tmp.name, "installed_plugins.json")),
            (cli.lib, "run", lambda *_args, **_kwargs: (0, "")),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_guard(self, text):
        folder = os.path.join(self.checkout, "plugin", "scripts", "suede")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "guard.py"), "w") as handle:
            handle.write(text)

    def test_checkout_passes_comparison_when_lock_is_current(self):
        self.assertTrue(dict(cli.doctor_checks(self.checkout))[COMPARISON])

    def test_checkout_fails_comparison_after_pull_without_relock(self):
        self.write_guard("rules merged since the last lock\n")
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[COMPARISON])

    def test_checkout_fails_comparison_when_never_locked(self):
        shutil.rmtree(self.locked)
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[COMPARISON])

    def test_locked_copy_reports_only_machine_checks(self):
        self.write_guard("rules merged since the last lock\n")
        self.assertEqual([label for label, _ok in cli.doctor_checks(self.locked)], MACHINE_CHECKS)

    def test_checkout_reports_machine_checks_and_the_comparison(self):
        labels = [label for label, _ok in cli.doctor_checks(self.checkout)]
        self.assertEqual(sorted(labels), sorted(MACHINE_CHECKS + [COMPARISON, PLUGIN, SETTINGS]))

    def install_plugin_copy(self):
        cache = os.path.join(os.path.dirname(self.checkout), "cache")
        shutil.copytree(os.path.join(self.checkout, "plugin"), cache)
        with open(cli.INSTALLED_PLUGINS, "w") as handle:
            json.dump({"plugins": {"suede@suede-home": [{"installPath": cache}]}}, handle)

    def test_plugin_check_passes_when_the_installed_copy_is_current(self):
        self.install_plugin_copy()
        self.assertTrue(dict(cli.doctor_checks(self.checkout))[PLUGIN])

    def test_plugin_check_fails_after_a_pull_without_reinstall(self):
        self.install_plugin_copy()
        self.write_guard("rules merged since the last install\n")
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[PLUGIN])

    def test_plugin_check_fails_when_the_plugin_was_never_installed(self):
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[PLUGIN])

    def install_managed_settings(self, settings):
        with open(cli.MANAGED_SETTINGS, "w") as handle:
            json.dump(settings, handle)

    def test_settings_check_passes_after_lock(self):
        self.install_managed_settings(SOURCE_SETTINGS)
        self.assertTrue(dict(cli.doctor_checks(self.checkout))[SETTINGS])

    def test_settings_check_fails_after_a_pull_without_relock(self):
        self.install_managed_settings({"sandbox": {"enabled": True}, "permissions": {"deny": ["Read(//**/.envrc)"]}})
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[SETTINGS])

    def test_settings_check_fails_when_a_value_differs(self):
        self.install_managed_settings({"sandbox": {"enabled": True, "network": {"allowLocalBinding": False}},
                                       "permissions": {"deny": ["Read(//**/.envrc)"]}})
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[SETTINGS])

    def test_settings_check_fails_when_a_deny_rule_is_missing(self):
        self.install_managed_settings({"sandbox": {"enabled": True, "network": {"allowLocalBinding": True}},
                                       "permissions": {"deny": []}})
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[SETTINGS])

    def test_settings_check_passes_with_keys_merged_from_an_earlier_admin_file(self):
        self.install_managed_settings({"sandbox": {"enabled": True, "network": {"allowLocalBinding": True}},
                                       "permissions": {"deny": ["Read(//etc/admin)", "Read(//**/.envrc)"]},
                                       "companyAnnouncements": ["from the admin"]})
        self.assertTrue(dict(cli.doctor_checks(self.checkout))[SETTINGS])

    def test_settings_check_fails_when_the_installed_sandbox_is_null(self):
        self.install_managed_settings({"sandbox": None, "permissions": {"deny": ["Read(//**/.envrc)"]}})
        checks = dict(cli.doctor_checks(self.checkout))
        self.assertFalse(checks[SETTINGS])
        self.assertFalse(checks[MACHINE_CHECKS[0]])

    def test_settings_check_fails_when_never_locked(self):
        self.assertFalse(dict(cli.doctor_checks(self.checkout))[SETTINGS])


if __name__ == "__main__":
    unittest.main()
