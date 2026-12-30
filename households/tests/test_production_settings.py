import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from homecycle.log_filters import (
    RedactInvitationTokensFilter,
    RedactingFormatter,
    redact_invitation_tokens,
)

BASE_DIR = Path(__file__).resolve().parents[2]


class ProductionSettingsTests(SimpleTestCase):
    def setUp(self):
        self.temp_root = Path(
            tempfile.mkdtemp(prefix="homecycle-production-settings-")
        )
        self.addCleanup(shutil.rmtree, self.temp_root, ignore_errors=True)
        self.base_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.temp_root),
            "LC_ALL": "C.UTF-8",
            "DJANGO_SETTINGS_MODULE": "homecycle.settings_production",
            "SECRET_KEY": "Aa0!Bb1@Cc2#Dd3$Ee4%Ff5^Gg6&Hh7*Ii8(Jj9)Kk0_Ll1+Mm2=Nn3-",
            "ALLOWED_HOSTS": "homecycle.example.test",
            "CSRF_TRUSTED_ORIGINS": "https://homecycle.example.test",
            "DATABASE_PATH": str(self.temp_root / "data" / "homecycle.sqlite3"),
            "STATIC_ROOT": str(self.temp_root / "staticfiles"),
            "HOUSEHOLD_TIMEZONE": "Asia/Manila",
            "LOG_LEVEL": "INFO",
        }

    def run_python(self, args, env_overrides=None):
        env = dict(self.base_env)
        if env_overrides:
            for key, value in env_overrides.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        return subprocess.run(
            [sys.executable, *args],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def run_manage_check(self, *args, env_overrides=None):
        return self.run_python(["manage.py", *args], env_overrides)

    def test_production_check_deploy_is_clean_with_valid_env(self):
        result = self.run_manage_check("check", "--deploy")
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        output = result.stdout + result.stderr
        self.assertNotIn("WARNINGS", output)
        self.assertNotIn("ERRORS", output)

    def test_production_settings_apply_secure_defaults_and_overrides(self):
        env_overrides = {"STATIC_ROOT": None}
        script = """
import json
import django
from django.conf import settings

django.setup()
print(json.dumps({
    "DEBUG": settings.DEBUG,
    "ALLOWED_HOSTS": settings.ALLOWED_HOSTS,
    "CSRF_TRUSTED_ORIGINS": settings.CSRF_TRUSTED_ORIGINS,
    "DATABASE_PATH": settings.DATABASES["default"]["NAME"],
    "STATIC_ROOT": str(settings.STATIC_ROOT),
    "STATIC_URL": settings.STATIC_URL,
    "TIME_ZONE": settings.TIME_ZONE,
    "SECURE_PROXY_SSL_HEADER": list(settings.SECURE_PROXY_SSL_HEADER),
    "SECURE_SSL_REDIRECT": settings.SECURE_SSL_REDIRECT,
    "SESSION_COOKIE_SECURE": settings.SESSION_COOKIE_SECURE,
    "SESSION_COOKIE_HTTPONLY": settings.SESSION_COOKIE_HTTPONLY,
    "CSRF_COOKIE_SECURE": settings.CSRF_COOKIE_SECURE,
    "CSRF_COOKIE_HTTPONLY": settings.CSRF_COOKIE_HTTPONLY,
    "SECURE_HSTS_SECONDS": settings.SECURE_HSTS_SECONDS,
    "SECURE_HSTS_INCLUDE_SUBDOMAINS": settings.SECURE_HSTS_INCLUDE_SUBDOMAINS,
    "SECURE_HSTS_PRELOAD": settings.SECURE_HSTS_PRELOAD,
    "SECURE_REFERRER_POLICY": settings.SECURE_REFERRER_POLICY,
    "SECURE_CONTENT_TYPE_NOSNIFF": settings.SECURE_CONTENT_TYPE_NOSNIFF,
    "X_FRAME_OPTIONS": settings.X_FRAME_OPTIONS,
    "LOG_LEVEL": settings.LOGGING["root"]["level"],
    "LOG_FORMATTER": settings.LOGGING["formatters"]["standard"]["()"],
}))
"""
        result = self.run_python(["-c", script], env_overrides=env_overrides)
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        payload = json.loads(result.stdout)
        self.assertFalse(payload["DEBUG"])
        self.assertEqual(payload["ALLOWED_HOSTS"], ["homecycle.example.test"])
        self.assertEqual(
            payload["CSRF_TRUSTED_ORIGINS"],
            ["https://homecycle.example.test"],
        )
        self.assertEqual(
            payload["DATABASE_PATH"],
            str(self.temp_root / "data" / "homecycle.sqlite3"),
        )
        self.assertEqual(payload["STATIC_ROOT"], "/opt/homecycle/staticfiles")
        self.assertEqual(payload["STATIC_URL"], "/static/")
        self.assertEqual(payload["TIME_ZONE"], "Asia/Manila")
        self.assertEqual(
            payload["SECURE_PROXY_SSL_HEADER"],
            ["HTTP_X_FORWARDED_PROTO", "https"],
        )
        for key in (
            "SECURE_SSL_REDIRECT",
            "SESSION_COOKIE_SECURE",
            "SESSION_COOKIE_HTTPONLY",
            "CSRF_COOKIE_SECURE",
            "CSRF_COOKIE_HTTPONLY",
            "SECURE_HSTS_INCLUDE_SUBDOMAINS",
            "SECURE_HSTS_PRELOAD",
            "SECURE_CONTENT_TYPE_NOSNIFF",
        ):
            self.assertTrue(payload[key], key)
        self.assertEqual(payload["SECURE_HSTS_SECONDS"], 31536000)
        self.assertEqual(payload["SECURE_REFERRER_POLICY"], "same-origin")
        self.assertEqual(payload["X_FRAME_OPTIONS"], "DENY")
        self.assertEqual(payload["LOG_LEVEL"], "INFO")
        self.assertEqual(
            payload["LOG_FORMATTER"],
            "homecycle.log_filters.RedactingFormatter",
        )

    def test_production_rejects_missing_or_weak_secret_key(self):
        cases = {
            "missing": None,
            "short": "too-short",
            "dev-key": "homecycle-development-key-change-before-deploy",
            "placeholder": "CHANGE_ME_" + "x" * 60,
            "django-insecure": "django-insecure-"
            + "Aa0!Bb1@Cc2#Dd3$Ee4%Ff5^Gg6&Hh7*Ii8(Jj9)Kk0_Ll1+Mm2=Nn3-",
            "low-variety": "Aa1!" * 20,
        }
        for label, secret_key in cases.items():
            with self.subTest(label=label):
                result = self.run_manage_check(
                    "check",
                    env_overrides={"SECRET_KEY": secret_key},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("SECRET_KEY", result.stderr)

    def test_production_rejects_invalid_hosts_and_csrf_origins(self):
        host_cases = {
            "missing": None,
            "empty": " ",
            "wildcard": "*",
            "partial-wildcard": "*.example.test",
            "leading-dot": ".example.test",
            "trailing-dot": "homecycle.example.test.",
            "port": "homecycle.example.test:443",
            "internal-whitespace": "bad host.example.test",
            "control-character": "homecycle.example\x01.test",
            "scheme": "https://homecycle.example.test",
        }
        for label, hosts in host_cases.items():
            with self.subTest(hosts=label):
                result = self.run_manage_check(
                    "check",
                    env_overrides={"ALLOWED_HOSTS": hosts},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ALLOWED_HOSTS", result.stderr)

        origin_cases = {
            "missing": None,
            "empty": "",
            "http": "http://homecycle.example.test",
            "path": "https://homecycle.example.test/app",
            "trailing-slash": "https://homecycle.example.test/",
            "query": "https://homecycle.example.test?x=1",
            "wildcard": "https://*.example.test",
            "empty-host": "https://:443",
            "invalid-port": "https://example.com:bad",
            "zero-port": "https://example.com:0",
            "space-in-host": "https://exa mple.test",
            "tab-in-host": "https://exa\tmple.test",
            "control-in-host": "https://example.test\x01",
            "leading-dot-host": "https://.example.test",
            "trailing-dot-host": "https://example.test.",
        }
        for label, origin in origin_cases.items():
            with self.subTest(origin=label):
                result = self.run_manage_check(
                    "check",
                    env_overrides={"CSRF_TRUSTED_ORIGINS": origin},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("CSRF_TRUSTED_ORIGINS", result.stderr)

    def test_production_accepts_bracketed_ipv6_allowed_host(self):
        result = self.run_manage_check(
            "check",
            env_overrides={"ALLOWED_HOSTS": "homecycle.example.test,[::1]"},
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )

    def test_gunicorn_config_redacts_error_logs_and_disables_access_log(self):
        config_path = BASE_DIR / "deploy" / "gunicorn.conf.py"
        script = f"""
import importlib.util
import json
import logging
import logging.config

spec = importlib.util.spec_from_file_location(
    "homecycle_gunicorn_config", {str(config_path)!r}
)
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)
logging.config.dictConfig(config.logconfig_dict)
logging.getLogger("gunicorn.error").error(
    "failed /invitations/%s/", "gunicorn-secret-token"
)
logging.getLogger("gunicorn.error").error(
    "encoded %s", "%2Finvitations%2Fgunicorn-secret-token%2F"
)
logging.getLogger("gunicorn.access").info(
    "GET /invitations/access-secret-token/"
)
print(json.dumps({{
    "bind": config.bind,
    "workers": config.workers,
    "graceful_timeout": config.graceful_timeout,
    "accesslog": config.accesslog,
    "errorlog": config.errorlog,
}}))
"""
        result = self.run_python(["-c", script])
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload["bind"], "127.0.0.1:8000")
        self.assertEqual(payload["workers"], 1)
        self.assertEqual(payload["graceful_timeout"], 30)
        self.assertIsNone(payload["accesslog"])
        self.assertEqual(payload["errorlog"], "-")
        self.assertNotIn("gunicorn-secret-token", result.stderr)
        self.assertNotIn("access-secret-token", result.stderr)
        self.assertIn("/invitations/<redacted>/", result.stderr)
        self.assertIn("%2Finvitations%2F<redacted>%2F", result.stderr)

    def test_production_rejects_missing_relative_or_in_repo_database_path(self):
        cases = {
            "missing": None,
            "relative": "homecycle.sqlite3",
            "inside-repo": str(BASE_DIR / "homecycle.sqlite3"),
            "repo-dir": str(BASE_DIR),
        }
        for label, path in cases.items():
            with self.subTest(path=label):
                result = self.run_manage_check(
                    "check",
                    env_overrides={"DATABASE_PATH": path},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("DATABASE_PATH", result.stderr)

    def test_production_rejects_invalid_static_root_and_log_level(self):
        for label, overrides, expected in (
            (
                "relative-static-root",
                {"STATIC_ROOT": "staticfiles"},
                "STATIC_ROOT",
            ),
            ("invalid-log-level", {"LOG_LEVEL": "VERBOSE"}, "LOG_LEVEL"),
        ):
            with self.subTest(label=label):
                result = self.run_manage_check("check", env_overrides=overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)

    def test_logging_filter_redacts_invitation_tokens(self):
        token = "super-secret-invite-token"
        self.assertEqual(
            redact_invitation_tokens(f"GET /invitations/{token}/ HTTP/1.1"),
            "GET /invitations/<redacted>/ HTTP/1.1",
        )
        self.assertEqual(
            redact_invitation_tokens(
                f"GET /calendar/?next=%2Finvitations%2F{token}%2F HTTP/1.1"
            ),
            "GET /calendar/?next=%2Finvitations%2F<redacted>%2F HTTP/1.1",
        )
        self.assertEqual(
            redact_invitation_tokens(
                f"GET /calendar/?next=%2finvitations%2f{token}%2f HTTP/1.1"
            ),
            "GET /calendar/?next=%2finvitations%2f<redacted>%2f HTTP/1.1",
        )
        record = logging.LogRecord(
            name="django.request",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Error at %s",
            args=(f"https://homecycle.example.test/invitations/{token}/",),
            exc_info=None,
        )
        RedactInvitationTokensFilter().filter(record)
        self.assertNotIn(token, record.getMessage())
        self.assertIn("/invitations/<redacted>/", record.getMessage())

        dict_record = logging.LogRecord(
            name="django.request",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Error at %(path)s",
            args=({"path": f"/invitations/{token}/"},),
            exc_info=None,
        )
        RedactInvitationTokensFilter().filter(dict_record)
        self.assertNotIn(token, dict_record.getMessage())

        encoded_record = logging.LogRecord(
            name="django.request",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Error at %s",
            args=(f"%2Finvitations%2F{token}%2F",),
            exc_info=None,
        )
        RedactInvitationTokensFilter().filter(encoded_record)
        self.assertNotIn(token, encoded_record.getMessage())
        self.assertIn("%2Finvitations%2F<redacted>%2F", encoded_record.getMessage())

    def test_redacting_formatter_redacts_rendered_message_args_and_traceback(self):
        token = "formatter-secret-token"
        formatter = RedactingFormatter("%(message)s")

        args_record = logging.LogRecord(
            name="homecycle",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Failed at %s",
            args=(f"%2Finvitations%2F{token}%2F",),
            exc_info=None,
        )
        rendered = formatter.format(args_record)
        self.assertNotIn(token, rendered)
        self.assertIn("%2Finvitations%2F<redacted>%2F", rendered)

        exception_record = logging.LogRecord(
            name="homecycle",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Failure: %s",
            args=(Exception(f"bad /invitations/{token}/"),),
            exc_info=None,
        )
        rendered_exception = formatter.format(exception_record)
        self.assertNotIn(token, rendered_exception)
        self.assertIn("/invitations/<redacted>/", rendered_exception)

        try:
            raise RuntimeError(
                f"boom /invitations/{token}/ %2Finvitations%2F{token}%2F"
            )
        except RuntimeError:
            exc_info = sys.exc_info()
        traceback_record = logging.LogRecord(
            name="homecycle",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Unhandled error",
            args=(),
            exc_info=exc_info,
        )
        rendered_traceback = formatter.format(traceback_record)
        self.assertNotIn(token, rendered_traceback)
        self.assertIn("/invitations/<redacted>/", rendered_traceback)
        self.assertIn("%2Finvitations%2F<redacted>%2F", rendered_traceback)
