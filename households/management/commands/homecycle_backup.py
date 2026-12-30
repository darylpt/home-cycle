import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from households.backup import (
    DEFAULT_RETENTION_COUNT,
    DEFAULT_RETENTION_DAYS,
    BackupError,
    create_backup,
)


class Command(BaseCommand):
    help = "Create a verified, encrypted SQLite backup with a manifest."

    def add_arguments(self, parser):
        parser.add_argument(
            "--database",
            default=None,
            help="Live SQLite database path (defaults to settings DATABASES['default']['NAME']).",
        )
        parser.add_argument("--backup-dir", required=True)
        parser.add_argument("--key-file", required=True)
        parser.add_argument(
            "--retention-count",
            type=int,
            default=DEFAULT_RETENTION_COUNT,
        )
        parser.add_argument(
            "--retention-days",
            type=int,
            default=DEFAULT_RETENTION_DAYS,
        )

    def handle(self, *args, **options):
        database_path = options["database"] or settings.DATABASES["default"]["NAME"]
        try:
            summary = create_backup(
                database_path,
                options["backup_dir"],
                options["key_file"],
                retention_count=options["retention_count"],
                retention_days=options["retention_days"],
            )
        except (BackupError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(summary, indent=2, sort_keys=True))
