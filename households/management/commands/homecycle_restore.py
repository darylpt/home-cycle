import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from households.backup import BackupError, restore_backup


class Command(BaseCommand):
    help = "Verify and restore an encrypted HomeCycle SQLite backup."

    def add_arguments(self, parser):
        parser.add_argument("--backup-file", required=True)
        parser.add_argument(
            "--manifest",
            default=None,
            help=(
                "Manifest JSON path (defaults to the backup filename with its "
                ".backup suffix replaced by .manifest.json)."
            ),
        )
        parser.add_argument("--key-file", required=True)
        parser.add_argument(
            "--database",
            default=None,
            help="Target SQLite database path (defaults to settings DATABASES['default']['NAME']).",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Required to replace an existing database or sidecar files.",
        )
        parser.add_argument(
            "--owner",
            default=None,
            help=(
                "Optional owner username or numeric uid for the restored database "
                "(defaults to the existing target owner, or current user for a new target)."
            ),
        )
        parser.add_argument(
            "--group",
            default=None,
            help=(
                "Optional group name or numeric gid for the restored database "
                "(defaults to the existing target group, or current group for a new target)."
            ),
        )

    def handle(self, *args, **options):
        backup_file = Path(options["backup_file"])
        manifest_file = (
            Path(options["manifest"])
            if options["manifest"]
            else backup_file.with_suffix(".manifest.json")
        )
        database_path = options["database"] or settings.DATABASES["default"]["NAME"]
        try:
            summary = restore_backup(
                backup_file,
                manifest_file,
                options["key_file"],
                database_path,
                force=options["force"],
                owner=options["owner"],
                group=options["group"],
            )
        except (BackupError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(summary, indent=2, sort_keys=True))
