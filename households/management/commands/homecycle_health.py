import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from households.backup import (
    DEFAULT_MAX_BACKUP_AGE_HOURS,
    DEFAULT_MIN_DISK_FREE_MB,
    BackupError,
    check_health,
)


class Command(BaseCommand):
    help = "Run read-only database, backup freshness/hash and disk checks."

    def add_arguments(self, parser):
        parser.add_argument(
            "--database",
            default=None,
            help="SQLite database path (defaults to settings DATABASES['default']['NAME']).",
        )
        parser.add_argument("--backup-dir", required=True)
        parser.add_argument(
            "--max-backup-age-hours",
            type=int,
            default=DEFAULT_MAX_BACKUP_AGE_HOURS,
        )
        parser.add_argument(
            "--min-disk-free-mb",
            type=int,
            default=DEFAULT_MIN_DISK_FREE_MB,
        )
        parser.add_argument(
            "--key-file",
            default=None,
            help="Optional backup key for HMAC verification.",
        )

    def handle(self, *args, **options):
        database_path = options["database"] or settings.DATABASES["default"]["NAME"]
        try:
            exit_code, report = check_health(
                database_path,
                options["backup_dir"],
                max_backup_age_hours=options["max_backup_age_hours"],
                min_disk_free_mb=options["min_disk_free_mb"],
                key_file=options["key_file"],
            )
        except BackupError as exc:
            raise CommandError(str(exc)) from exc
        except OSError as exc:
            exit_code = 1
            report = {
                "status": "error",
                "exit_code": exit_code,
                "database": {"path": str(database_path), "ok": False},
                "backup": {"path": str(options["backup_dir"]), "ok": False},
                "disk": {"ok": False},
                "issues": [{"level": "error", "message": str(exc)}],
            }
        self.stdout.write(json.dumps(report, indent=2, sort_keys=True))
        if exit_code:
            raise SystemExit(exit_code)
