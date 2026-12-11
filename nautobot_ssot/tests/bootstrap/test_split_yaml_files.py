"""Tests for loading Bootstrap settings from per-key YAML files and for the split script."""

import ast
import io
import os
import runpy
import shutil
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from unittest import TestCase
from unittest.mock import MagicMock, patch

import yaml
from django.conf import settings

from nautobot_ssot.integrations.bootstrap import split_yaml
from nautobot_ssot.integrations.bootstrap.constants import YAML_EXTENSIONS
from nautobot_ssot.integrations.bootstrap.diffsync.adapters import bootstrap as bootstrap_module
from nautobot_ssot.integrations.bootstrap.diffsync.adapters.bootstrap import (
    BootstrapAdapter,
    BootstrapFileError,
    read_bootstrap_files,
    read_split_directory,
)

FIXTURES = os.path.join(os.path.dirname(split_yaml.__file__), "fixtures")
GLOBAL_SETTINGS_FILE = os.path.join(FIXTURES, "global_settings.yml")
DEVELOP_FILE = os.path.join(FIXTURES, "develop.yml")
ENVIRONMENT_LABEL = settings.PLUGINS_CONFIG.get("nautobot_ssot", {}).get(
    "bootstrap_nautobot_environment_branch", "develop"
)


def load_yaml(path):
    """Load a YAML file."""
    with open(path, encoding="utf-8") as file:
        return yaml.safe_load(file)


def write_file(path, text):
    """Write text to a file, creating its directory if needed."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        file.write(text)


def write_split_directory(path, data):
    """Write one YAML file per top-level key of `data` into `path`."""
    for key, value in data.items():
        write_file(os.path.join(path, f"{key}.yml"), yaml.safe_dump(value))


class TempDirTestCase(TestCase):
    """Give each test its own temporary directory."""

    def setUp(self):
        """Create the temporary directory."""
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def path(self, *parts):
        """Return a path inside the temporary directory."""
        return os.path.join(self.tmp, *parts)


class TestReadBootstrapFiles(TempDirTestCase):
    """Test reading Bootstrap YAML files from a directory."""

    def test_single_file_still_works(self):
        shutil.copy(GLOBAL_SETTINGS_FILE, self.path("global_settings.yml"))
        shutil.copy(DEVELOP_FILE, self.path("develop.yaml"))
        data = read_bootstrap_files(self.tmp, ["global_settings", "develop"])
        self.assertEqual(data["global_settings"], load_yaml(GLOBAL_SETTINGS_FILE))
        self.assertEqual(data["develop"], load_yaml(DEVELOP_FILE))

    def test_subdirectory_matches_single_file(self):
        expected = load_yaml(GLOBAL_SETTINGS_FILE)
        write_split_directory(self.path("global_settings"), expected)
        data = read_bootstrap_files(self.tmp, ["global_settings"])
        self.assertEqual(data["global_settings"], expected)

    def test_environment_subdirectory(self):
        shutil.copy(GLOBAL_SETTINGS_FILE, self.path("global_settings.yml"))
        write_split_directory(self.path("develop"), load_yaml(DEVELOP_FILE))
        data = read_bootstrap_files(self.tmp, ["global_settings", "develop"])
        self.assertEqual(data["develop"], load_yaml(DEVELOP_FILE))
        self.assertEqual(data["global_settings"], load_yaml(GLOBAL_SETTINGS_FILE))

    def test_subdirectory_accepts_yaml_and_ignores_other_files(self):
        write_file(self.path("global_settings", "vlan.yaml"), "- name: one\n")
        write_file(self.path("global_settings", "README.md"), "notes\n")
        os.makedirs(self.path("global_settings", "old.yml"))
        self.assertEqual(read_split_directory(self.path("global_settings")), {"vlan": [{"name": "one"}]})

    def test_unlisted_subdirectories_are_ignored(self):
        write_file(self.path("config_contexts", "vlan.yml"), "- name: one\n")
        self.assertEqual(read_bootstrap_files(self.tmp, ["global_settings"]), {})

    def test_file_and_subdirectory_is_an_error(self):
        shutil.copy(DEVELOP_FILE, self.path("develop.yml"))
        write_file(self.path("develop", "git_repository.yml"), "[]\n")
        with self.assertRaises(BootstrapFileError) as context:
            read_bootstrap_files(self.tmp, ["global_settings", "develop"])
        self.assertIn(self.path("develop.yml"), str(context.exception))
        self.assertIn(self.path("develop") + "/", str(context.exception))

    def test_duplicate_key_files_is_an_error(self):
        write_file(self.path("global_settings", "vlan.yml"), "[]\n")
        write_file(self.path("global_settings", "vlan.yaml"), "[]\n")
        with self.assertRaises(BootstrapFileError) as context:
            read_bootstrap_files(self.tmp, ["global_settings"])
        self.assertIn(self.path("global_settings", "vlan.yml"), str(context.exception))
        self.assertIn(self.path("global_settings", "vlan.yaml"), str(context.exception))


class TestBootstrapAdapterLoad(TempDirTestCase):
    """Test that BootstrapAdapter.load() reads per-key files from both sources."""

    def setUp(self):
        """Build an adapter with a mocked job and no model loading."""
        super().setUp()
        self.job = MagicMock()
        self.adapter = BootstrapAdapter(job=self.job, sync=None)
        patcher = patch.object(BootstrapAdapter, "load_model")
        self.load_model = patcher.start()
        self.addCleanup(patcher.stop)

    def _write_split_settings(self):
        write_split_directory(self.path("global_settings"), load_yaml(GLOBAL_SETTINGS_FILE))
        write_split_directory(self.path(ENVIRONMENT_LABEL), load_yaml(DEVELOP_FILE))

    def test_load_from_fixtures_directory(self):
        self._write_split_settings()
        with patch.object(bootstrap_module, "FIXTURES_PATH", self.tmp):
            self.adapter.load()
        self.assertEqual(bootstrap_module.global_settings, load_yaml(GLOBAL_SETTINGS_FILE))
        self.assertEqual(self.adapter.branch_vars, load_yaml(DEVELOP_FILE))

    def test_load_fails_when_file_and_subdirectory_exist(self):
        self._write_split_settings()
        shutil.copy(GLOBAL_SETTINGS_FILE, self.path("global_settings.yml"))
        with patch.object(bootstrap_module, "FIXTURES_PATH", self.tmp):
            with self.assertRaises(BootstrapFileError):
                self.adapter.load()
        self.job.logger.error.assert_called_once()
        self.assertIn("global_settings.yml", self.job.logger.error.call_args[0][0])
        self.load_model.assert_not_called()

    @patch.object(bootstrap_module, "ensure_git_repository")
    @patch.object(bootstrap_module, "is_running_tests", return_value=False)
    def test_load_from_git_repository(self, _is_running_tests, ensure_git_repository):
        self._write_split_settings()
        repo = MagicMock(filesystem_path=self.tmp)
        repo.name = "Bootstrap"
        self.job.load_source = "git"
        self.addCleanup(os.chdir, os.getcwd())
        with patch.object(bootstrap_module.GitRepository.objects, "filter", return_value=[repo]):
            self.adapter.load()
        ensure_git_repository.assert_called_once_with(repository_record=repo)
        self.assertEqual(bootstrap_module.global_settings, load_yaml(GLOBAL_SETTINGS_FILE))
        self.assertEqual(self.adapter.branch_vars, load_yaml(DEVELOP_FILE))

    @patch.object(bootstrap_module, "is_running_tests", return_value=False)
    def test_load_without_git_repository(self, _is_running_tests):
        self.job.load_source = "git"
        with patch.object(bootstrap_module.GitRepository.objects, "filter", return_value=[]):
            self.adapter.load()
        self.job.logger.warning.assert_called_once()
        self.job.logger.error.assert_called_once()
        self.load_model.assert_not_called()


COMMENTED_YAML = """\
---
# Global settings for the lab.
tenant_group:  # groups first
  - name: "Group1"  # the main group
    parent:

# Tenants
tenant:
  - name: "Backbone"
    # tenant_group: "Group2"
    tenant_group: "Group1"
note: |
  first line
    indented line
vlan: []
"""


class TestSplitYaml(TempDirTestCase):
    """Test the script that splits a YAML file into per-key files."""

    def _split(self, text, name="global_settings.yml", **kwargs):
        source = self.path(name)
        write_file(source, text)
        return source, split_yaml.split_file(source, **kwargs)

    def test_round_trip_of_fixture(self):
        for fixture in (GLOBAL_SETTINGS_FILE, DEVELOP_FILE):
            source = self.path(os.path.basename(fixture))
            shutil.copy(fixture, source)
            split_yaml.split_file(source)
            directory = os.path.splitext(source)[0]
            self.assertEqual(read_split_directory(directory), load_yaml(fixture))
        os.remove(self.path("global_settings.yml"))
        data = read_bootstrap_files(self.tmp, ["global_settings"])
        self.assertEqual(data["global_settings"], load_yaml(GLOBAL_SETTINGS_FILE))

    def test_comments_and_formatting_kept(self):
        _, written = self._split(COMMENTED_YAML)
        self.assertEqual(
            [os.path.basename(path) for path in written], ["tenant_group.yml", "tenant.yml", "note.yml", "vlan.yml"]
        )
        with open(written[0], encoding="utf-8") as file:
            self.assertEqual(
                file.read(),
                '---\n# Global settings for the lab.\n# groups first\n- name: "Group1"  # the main group\n  parent:\n',
            )
        with open(written[1], encoding="utf-8") as file:
            self.assertEqual(
                file.read(), '# Tenants\n- name: "Backbone"\n  # tenant_group: "Group2"\n  tenant_group: "Group1"\n'
            )
        with open(written[2], encoding="utf-8") as file:
            self.assertEqual(file.read(), "|\n  first line\n    indented line\n")
        self.assertEqual(read_split_directory(self.path("global_settings")), yaml.safe_load(COMMENTED_YAML))

    def test_original_kept_by_default(self):
        source, written = self._split("\nvlan:\n\n  - name: one\n\n")
        self.assertTrue(os.path.exists(source))
        with open(written[0], encoding="utf-8") as file:
            self.assertEqual(file.read(), "- name: one\n")

    def test_remove_flag_deletes_original(self):
        source = self.path("develop.yaml")
        write_file(source, "git_repository:\n  - name: default\n")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(split_yaml.main(["--remove", source]), 0)
        self.assertFalse(os.path.exists(source))
        self.assertTrue(os.path.exists(self.path("develop", "git_repository.yaml")))
        self.assertIn(f"Removed {source}", out.getvalue())

    def test_refuses_to_overwrite(self):
        write_file(self.path("global_settings", "vlan.yaml"), "[]\n")
        with self.assertRaises(split_yaml.SplitError) as context:
            self._split("tenant: []\nvlan:\n  - name: ten\n", remove=True)
        self.assertIn("vlan.yaml", str(context.exception))
        self.assertTrue(os.path.exists(self.path("global_settings.yml")))
        self.assertFalse(os.path.exists(self.path("global_settings", "tenant.yml")))

    def test_refuses_when_data_would_change(self):
        with self.assertRaisesRegex(split_yaml.SplitError, "same data"):
            self._split("yes: 1\nvlan: []\n")
        with self.assertRaisesRegex(split_yaml.SplitError, "global_settings.yml"):
            self._split("tenant: &shared []\nvlan: *shared\n")
        self.assertFalse(os.path.exists(self.path("global_settings")))

    def test_refuses_unsplittable_files(self):
        cases = {
            "- one\n": "mapping",
            "{vlan: []}\n": "no top-level keys",
            "vlan: []\nvlan: [1]\n": "more than once",
        }
        for text, message in cases.items():
            with self.subTest(text=text), self.assertRaisesRegex(split_yaml.SplitError, message):
                self._split(text)
        with self.assertRaisesRegex(split_yaml.SplitError, "not a .yml or .yaml file"):
            split_yaml.split_file(self.path("global_settings.json"))

    def test_main_reports_errors(self):
        good = self.path("good.yml")
        write_file(good, "vlan: []\n")
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            status = split_yaml.main([self.path("missing.yml"), good])
        self.assertEqual(status, 1)
        self.assertIn("missing.yml", err.getvalue())
        self.assertIn(f"Wrote {self.path('good', 'vlan.yml')}", out.getvalue())
        self.assertIn(f"Remove {good}", out.getvalue())

    def test_runs_as_module(self):
        source = self.path("global_settings.yml")
        write_file(source, "vlan: []\n")
        argv = ["split_yaml", source]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()), patch.dict(sys.modules):
            sys.modules.pop("nautobot_ssot.integrations.bootstrap.split_yaml", None)
            with self.assertRaises(SystemExit) as context:
                runpy.run_module("nautobot_ssot.integrations.bootstrap.split_yaml", run_name="__main__")
        self.assertEqual(context.exception.code, 0)
        self.assertEqual(load_yaml(self.path("global_settings", "vlan.yml")), [])

    def test_script_imports_only_stdlib_and_yaml(self):
        with open(split_yaml.__file__, "r", encoding="utf-8") as file:
            tree = ast.parse(file.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertEqual(imported, {"argparse", "os", "re", "sys", "yaml"})

    def test_script_extensions_match_loader(self):
        self.assertEqual(split_yaml.YAML_EXTENSIONS, YAML_EXTENSIONS)
