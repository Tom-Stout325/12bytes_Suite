import os
from pathlib import Path
import subprocess
import sys

from django.test import SimpleTestCase


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHECK_SETTINGS = """
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import django
import environ

original_exists = Path.exists
original_read_env = environ.Env.read_env
environment_files = {environment_files!r}


def exists(path):
    if path.name in (".env", ".env.local"):
        return path.name in environment_files
    return original_exists(path)


def read_env(path, **kwargs):
    return original_read_env(StringIO(environment_files[Path(path).name]), **kwargs)


with patch.object(Path, "exists", exists), patch.object(environ.Env, "read_env", side_effect=read_env):
    django.setup()
    from django.conf import settings

    expected = {expected!r}
    if expected is None:
        assert settings.SECRET_KEY, "Missing development fallback"
    else:
        assert settings.SECRET_KEY == expected, "Settings did not preserve the supplied key"
    assert not settings.SECRET_KEY_FALLBACKS, "Unexpected signing fallback keys"
"""


class SecretKeySettingsTests(SimpleTestCase):
    def load_settings(self, module, *, supplied=None, expected=None, environment_files=None):
        isolated_env = {
            "PATH": os.defpath,
            "DJANGO_SETTINGS_MODULE": f"project.settings.{module}",
            "DATABASE_URL": "sqlite:///:memory:",
        }
        if supplied is not None:
            isolated_env["SECRET_KEY"] = supplied
        return subprocess.run(
            [sys.executable, "-B", "-c", CHECK_SETTINGS.format(
                expected=expected, environment_files=environment_files or {},
            )],
            cwd=PROJECT_ROOT,
            env=isolated_env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def assert_starts(self, module, **kwargs):
        result = self.load_settings(module, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_production_rejects(self, **kwargs):
        result = self.load_settings("prod", **kwargs)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured: Production requires a nonempty SECRET_KEY.", result.stderr)

    def test_development_starts_without_a_key(self):
        self.assert_starts("dev")

    def test_development_accepts_an_environment_key(self):
        self.assert_starts("dev", supplied="placeholder-dev", expected="placeholder-dev")

    def test_production_rejects_missing_key(self):
        self.assert_production_rejects()

    def test_production_rejects_empty_and_whitespace_only_keys(self):
        for key in ("", "   "):
            with self.subTest(key=repr(key)):
                self.assert_production_rejects(supplied=key)

    def test_production_accepts_an_environment_key_without_normalizing_it(self):
        self.assert_starts("prod", supplied=" placeholder-production ", expected=" placeholder-production ")

    def test_production_cannot_inherit_the_development_override_file_or_fallback(self):
        local = {".env.local": "SECRET_KEY=placeholder-dev-file\n"}
        self.assert_starts("dev", expected="placeholder-dev-file", environment_files=local)
        self.assert_production_rejects(environment_files=local)

    def test_shared_env_and_development_override_file_precedence(self):
        files = {".env": "SECRET_KEY=placeholder-shared\n", ".env.local": "SECRET_KEY=placeholder-dev-file\n"}
        self.assert_starts("prod", expected="placeholder-shared", environment_files=files)
        self.assert_starts("prod", supplied="placeholder-deployment", expected="placeholder-deployment", environment_files=files)
        self.assert_production_rejects(supplied="", environment_files=files)
        self.assert_starts("dev", supplied="placeholder-shell", expected="placeholder-dev-file", environment_files=files)
