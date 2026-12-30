import fcntl
import grp
import hashlib
import hmac
import json
import logging
import os
import pwd
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

BACKUP_FORMAT = "homecycle-backup"
BACKUP_VERSION = 2
ENVELOPE_MAGIC = b"HOMECYCLE_BACKUP_ENVELOPE_V2\n"
OPENSSL_SALTED_MAGIC = b"Salted__"
SALT_SIZE = 8
ENVELOPE_CIPHER = "aes-256-cbc"
ENVELOPE_MAC = "hmac-sha256"
ENVELOPE_KDF = "openssl-pbkdf2"
PBKDF2_ITERATIONS = 200000
ENVELOPE_DIGEST = "sha256"
MAC_SIZE = 32
KEY_MIN_BYTES = 32
DEFAULT_RETENTION_COUNT = 14
DEFAULT_RETENTION_DAYS = 28
DEFAULT_MAX_BACKUP_AGE_HOURS = 26
DEFAULT_MIN_DISK_FREE_MB = 512
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DEGRADED = 2
CHUNK_SIZE = 1024 * 1024
SQLITE_TIMEOUT = 20
SQLITE_BACKUP_PAGES = 256
MAX_POSIX_ID = 2**32 - 2
BACKUP_LOCK_NAME = ".backup.lock"
RESTORE_LOCK_NAME = ".homecycle-restore.lock"

logger = logging.getLogger(__name__)


class BackupError(Exception):
    pass


def utc_now():
    return datetime.now(timezone.utc)


def format_utc(value):
    if value.tzinfo is None:
        raise BackupError("Timestamp must be timezone-aware.")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_utc(value):
    if not isinstance(value, str):
        raise BackupError("Timestamp must be an ISO-8601 UTC string.")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise BackupError(f"Invalid timestamp: {value!r}") from exc
        if parsed.tzinfo is None:
            raise BackupError(f"Timestamp must include a timezone: {value!r}")
        return parsed.astimezone(timezone.utc)
    return parsed.replace(tzinfo=timezone.utc)


def sha256_file(path):
    digest = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _fsync_directory(path):
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise BackupError(f"Cannot open directory for fsync: {exc}") from exc
    try:
        os.fsync(descriptor)
    except OSError as exc:
        raise BackupError(f"Cannot fsync directory: {exc}") from exc
    finally:
        os.close(descriptor)


def _require_private_regular_file(path, label):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise BackupError(f"{label} not found: {path}") from exc
    except OSError as exc:
        raise BackupError(f"Cannot inspect {label.lower()}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise BackupError(f"{label} must not be a symlink.")
    if not stat.S_ISREG(info.st_mode):
        raise BackupError(f"{label} must be a regular file.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise BackupError(
            f"{label} must not be readable or writable by group/others (mode {stat.S_IMODE(info.st_mode):04o})."
        )
    return path


def _require_private_directory(path, label, *, create=False):
    path = Path(path)
    if create and not path.exists() and not path.is_symlink():
        try:
            path.mkdir(parents=True, mode=0o700, exist_ok=True)
            os.chmod(path, 0o700)
        except OSError as exc:
            raise BackupError(f"Cannot create {label.lower()}: {exc}") from exc
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise BackupError(f"{label} not found: {path}") from exc
    except OSError as exc:
        raise BackupError(f"Cannot inspect {label.lower()}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise BackupError(f"{label} must not be a symlink.")
    if not stat.S_ISDIR(info.st_mode):
        raise BackupError(f"{label} must be a directory.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise BackupError(
            f"{label} permissions must be 0700 (found {stat.S_IMODE(info.st_mode):04o})."
        )
    return path


@contextmanager
def _private_lock(lock_path, label):
    path = Path(lock_path)
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise BackupError(f"Cannot open {label.lower()} {path}: {exc}") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise BackupError(f"{label} must be a regular file.")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise BackupError(
                f"{label} permissions must be private (mode 0600, found {stat.S_IMODE(info.st_mode):04o})."
            )
        if stat.S_IMODE(info.st_mode) != 0o600:
            try:
                os.fchmod(descriptor, 0o600)
            except OSError as exc:
                raise BackupError(f"Cannot set {label.lower()} mode: {exc}") from exc
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            raise BackupError(f"Cannot acquire {label.lower()}: {exc}") from exc
        try:
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(descriptor)


def _publish_no_clobber(source_path, destination_path):
    source_path = Path(source_path)
    destination_path = Path(destination_path)
    try:
        os.link(source_path, destination_path)
    except FileExistsError as exc:
        raise BackupError(
            f"Refusing to overwrite existing file: {destination_path.name}"
        ) from exc
    except OSError as exc:
        raise BackupError(
            f"Cannot publish {destination_path.name}: {exc}"
        ) from exc
    source_path.unlink(missing_ok=True)
    _fsync_directory(destination_path.parent)


def load_key_material(key_file):
    path = _require_private_regular_file(key_file, "Backup key file")
    try:
        material = path.read_bytes().strip()
    except OSError as exc:
        raise BackupError(f"Cannot read backup key file: {exc}") from exc
    if b"\n" in material or b"\r" in material:
        raise BackupError("Backup key file must contain a single-line secret.")
    if len(material) < KEY_MIN_BYTES:
        raise BackupError(
            f"Backup key file must contain at least {KEY_MIN_BYTES} bytes of secret material."
        )
    mac_key = hashlib.sha256(b"homecycle-backup-mac-v2:" + material).digest()
    return material, mac_key


def _openssl_binary():
    binary = shutil.which("openssl")
    if not binary:
        raise BackupError("openssl executable is required for backup encryption.")
    return binary


def _run_openssl(args, *, input_bytes=None):
    try:
        result = subprocess.run(
            [_openssl_binary(), *args],
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise BackupError(f"Failed to run openssl: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", errors="replace").strip()[:500]
        raise BackupError(f"openssl failed with exit code {result.returncode}: {message}")


def _openssl_encrypt(plain_path, cipher_path, key_material):
    _run_openssl(
        [
            "enc",
            "-aes-256-cbc",
            "-pbkdf2",
            "-iter",
            str(PBKDF2_ITERATIONS),
            "-salt",
            "-md",
            ENVELOPE_DIGEST,
            "-pass",
            "stdin",
            "-in",
            str(plain_path),
            "-out",
            str(cipher_path),
        ],
        input_bytes=key_material + b"\n",
    )


def _openssl_decrypt(salted_path, plain_path, key_material):
    _run_openssl(
        [
            "enc",
            "-d",
            "-aes-256-cbc",
            "-pbkdf2",
            "-iter",
            str(PBKDF2_ITERATIONS),
            "-md",
            ENVELOPE_DIGEST,
            "-pass",
            "stdin",
            "-in",
            str(salted_path),
            "-out",
            str(plain_path),
        ],
        input_bytes=key_material + b"\n",
    )


def _parse_openssl_salted_header(cipher_path):
    try:
        with Path(cipher_path).open("rb") as handle:
            header = handle.read(len(OPENSSL_SALTED_MAGIC) + SALT_SIZE)
    except OSError as exc:
        raise BackupError(f"Cannot read OpenSSL output: {exc}") from exc
    if (
        len(header) != len(OPENSSL_SALTED_MAGIC) + SALT_SIZE
        or header[: len(OPENSSL_SALTED_MAGIC)] != OPENSSL_SALTED_MAGIC
    ):
        raise BackupError("OpenSSL output is missing the expected Salted__ header.")
    return header[len(OPENSSL_SALTED_MAGIC) :]


def _sqlite_uri(path, mode="ro"):
    resolved = Path(path).resolve()
    return f"file:{quote(str(resolved), safe='/')}?mode={mode}"


def _sqlite_readonly_connection(path):
    connection = sqlite3.connect(
        _sqlite_uri(path, "ro"),
        uri=True,
        timeout=SQLITE_TIMEOUT,
    )
    connection.execute("PRAGMA query_only = ON")
    return connection


def create_sqlite_snapshot(source_path, destination_path):
    source_path = Path(source_path)
    destination_path = Path(destination_path)
    if source_path.is_symlink() or not source_path.is_file():
        raise BackupError(f"Database file not found: {source_path}")
    try:
        descriptor = os.open(
            destination_path,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
        os.close(descriptor)
        os.chmod(destination_path, 0o600)
        source = _sqlite_readonly_connection(source_path)
        try:
            destination = sqlite3.connect(
                str(destination_path),
                timeout=SQLITE_TIMEOUT,
            )
            try:
                source.backup(destination, pages=SQLITE_BACKUP_PAGES)
            finally:
                destination.close()
        finally:
            source.close()
        os.chmod(destination_path, 0o600)
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite online backup failed: {exc}") from exc
    except OSError as exc:
        raise BackupError(f"Cannot write SQLite snapshot: {exc}") from exc


def inspect_sqlite_database(path, *, integrity_check=True, foreign_key_check=True):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise BackupError(f"SQLite database not found: {path}")
    try:
        connection = _sqlite_readonly_connection(path)
        try:
            if integrity_check:
                rows = connection.execute("PRAGMA integrity_check").fetchall()
                if rows != [("ok",)]:
                    raise BackupError(
                        f"SQLite integrity_check failed: {rows[:3]}"
                    )
            if foreign_key_check:
                rows = connection.execute("PRAGMA foreign_key_check").fetchall()
                if rows:
                    raise BackupError(
                        f"SQLite foreign_key_check failed: {rows[:3]}"
                    )
            user_version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            schema_rows = connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
            ).fetchall()
            schema_payload = json.dumps(
                schema_rows,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            schema_sha256 = hashlib.sha256(schema_payload).hexdigest()
            migration_count = 0
            latest_migration = None
            try:
                migration_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM django_migrations"
                    ).fetchone()[0]
                )
                latest_row = connection.execute(
                    "SELECT app, name FROM django_migrations ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if latest_row:
                    latest_migration = f"{latest_row[0]}.{latest_row[1]}"
            except sqlite3.OperationalError:
                pass
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite verification failed: {exc}") from exc
    return {
        "user_version": user_version,
        "schema_sha256": schema_sha256,
        "migration_count": migration_count,
        "latest_migration": latest_migration,
    }


def quick_check_sqlite_database(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise BackupError(f"Database file not found: {path}")
    try:
        connection = _sqlite_readonly_connection(path)
        try:
            rows = connection.execute("PRAGMA quick_check").fetchall()
            if rows != [("ok",)]:
                raise BackupError(f"SQLite quick_check failed: {rows[:3]}")
            connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite read-only check failed: {exc}") from exc


def _is_hex(value, length):
    if not isinstance(value, str) or len(value) != length:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


def _is_non_bool_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def load_manifest(manifest_path):
    path = _require_private_regular_file(manifest_path, "Backup manifest")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"Cannot parse backup manifest: {exc}") from exc
    if not isinstance(raw, dict):
        raise BackupError("Backup manifest must be a JSON object.")
    if raw.get("format") != BACKUP_FORMAT or raw.get("version") != BACKUP_VERSION:
        raise BackupError("Unsupported backup manifest format or version.")
    required = (
        "created_at",
        "backup_file",
        "plaintext_size",
        "plaintext_sha256",
        "envelope_size",
        "envelope_sha256",
        "ciphertext_size",
        "ciphertext_sha256",
        "salt_hex",
        "hmac_sha256",
        "envelope",
        "sqlite",
    )
    for key in required:
        if key not in raw:
            raise BackupError(f"Backup manifest is missing required field: {key}")
    parse_utc(raw["created_at"])
    backup_file = raw["backup_file"]
    if (
        not isinstance(backup_file, str)
        or not backup_file
        or backup_file in {".", ".."}
        or backup_file == ".backup"
        or "/" in backup_file
        or "\\" in backup_file
        or "\x00" in backup_file
        or backup_file != backup_file.strip()
        or not backup_file.endswith(".backup")
        or Path(backup_file).name != backup_file
    ):
        raise BackupError(
            "Backup manifest backup_file must be a plain .backup filename without path separators."
        )
    for field in ("envelope_sha256", "plaintext_sha256", "ciphertext_sha256"):
        if not _is_hex(raw[field], 64):
            raise BackupError(f"Backup manifest field {field} is invalid.")
    if not _is_hex(raw["salt_hex"], SALT_SIZE * 2):
        raise BackupError("Backup manifest salt is invalid.")
    if not _is_hex(raw["hmac_sha256"], MAC_SIZE * 2):
        raise BackupError("Backup manifest HMAC is invalid.")
    for field in ("plaintext_size", "envelope_size", "ciphertext_size"):
        if not _is_non_bool_int(raw[field]) or raw[field] < 0:
            raise BackupError(f"Backup manifest field {field} is invalid.")
    if not isinstance(raw["sqlite"], dict):
        raise BackupError("Backup manifest sqlite metadata is invalid.")
    sqlite_meta = raw["sqlite"]
    if not _is_non_bool_int(sqlite_meta.get("user_version")):
        raise BackupError("Backup manifest sqlite user_version is invalid.")
    if not _is_hex(sqlite_meta.get("schema_sha256"), 64):
        raise BackupError("Backup manifest sqlite schema hash is invalid.")
    if (
        not _is_non_bool_int(sqlite_meta.get("migration_count"))
        or sqlite_meta["migration_count"] < 0
    ):
        raise BackupError("Backup manifest sqlite migration_count is invalid.")
    if "latest_migration" in sqlite_meta and not (
        sqlite_meta["latest_migration"] is None
        or isinstance(sqlite_meta["latest_migration"], str)
    ):
        raise BackupError("Backup manifest latest_migration is invalid.")
    envelope = raw.get("envelope")
    if not isinstance(envelope, dict):
        raise BackupError("Backup manifest envelope metadata is invalid.")
    if (
        envelope.get("magic") != ENVELOPE_MAGIC.decode("ascii").strip()
        or envelope.get("cipher") != ENVELOPE_CIPHER
        or envelope.get("mac") != ENVELOPE_MAC
        or envelope.get("version") != BACKUP_VERSION
        or envelope.get("kdf") != ENVELOPE_KDF
        or envelope.get("pbkdf2_iterations") != PBKDF2_ITERATIONS
        or envelope.get("digest") != ENVELOPE_DIGEST
    ):
        raise BackupError("Backup manifest envelope algorithm/version is unsupported.")
    return raw


def verify_envelope(manifest, backup_path, *, mac_key=None):
    backup_path = Path(backup_path)
    if backup_path.name != manifest["backup_file"]:
        raise BackupError(
            "Selected backup file does not match manifest backup_file."
        )
    backup_path = _require_private_regular_file(backup_path, "Backup file")
    try:
        actual_envelope_size = backup_path.lstat().st_size
    except OSError as exc:
        raise BackupError(f"Cannot inspect backup file: {exc}") from exc
    if actual_envelope_size != manifest["envelope_size"]:
        raise BackupError("Backup envelope size does not match manifest.")
    expected_cipher_size = manifest["ciphertext_size"]
    if (
        manifest["envelope_size"]
        != len(ENVELOPE_MAGIC) + SALT_SIZE + expected_cipher_size + MAC_SIZE
    ):
        raise BackupError("Backup manifest envelope sizes are inconsistent.")

    envelope_hash = hashlib.sha256()
    cipher_hash = hashlib.sha256()
    mac = hmac.new(mac_key, digestmod=hashlib.sha256) if mac_key is not None else None
    try:
        with backup_path.open("rb") as handle:
            magic = handle.read(len(ENVELOPE_MAGIC))
            if magic != ENVELOPE_MAGIC:
                raise BackupError("Backup envelope magic/version is invalid.")
            salt = handle.read(SALT_SIZE)
            if len(salt) != SALT_SIZE:
                raise BackupError("Backup envelope is truncated.")
            envelope_hash.update(magic)
            envelope_hash.update(salt)
            if mac is not None:
                mac.update(magic)
                mac.update(salt)
            remaining = expected_cipher_size
            cipher_size = 0
            while remaining > 0:
                chunk = handle.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    raise BackupError("Backup envelope is truncated.")
                cipher_size += len(chunk)
                cipher_hash.update(chunk)
                envelope_hash.update(chunk)
                if mac is not None:
                    mac.update(chunk)
                remaining -= len(chunk)
            stored_mac = handle.read(MAC_SIZE)
            if len(stored_mac) != MAC_SIZE:
                raise BackupError("Backup envelope MAC is truncated.")
            if handle.read(1):
                raise BackupError("Backup envelope has unexpected trailing bytes.")
            envelope_hash.update(stored_mac)
    except OSError as exc:
        raise BackupError(f"Cannot read backup file: {exc}") from exc

    if cipher_size != expected_cipher_size:
        raise BackupError("Backup ciphertext size does not match manifest.")
    if salt.hex() != manifest["salt_hex"]:
        raise BackupError("Backup salt does not match manifest.")
    if stored_mac.hex() != manifest["hmac_sha256"]:
        raise BackupError("Backup HMAC does not match manifest.")
    if cipher_hash.hexdigest() != manifest["ciphertext_sha256"]:
        raise BackupError("Backup ciphertext SHA-256 does not match manifest.")
    if envelope_hash.hexdigest() != manifest["envelope_sha256"]:
        raise BackupError("Backup envelope SHA-256 does not match manifest.")
    if mac is not None:
        if not hmac.compare_digest(mac.digest(), stored_mac):
            raise BackupError(
                "Backup HMAC verification failed (wrong key or tampered file)."
            )
    return {"salt": salt, "stored_mac": stored_mac}


def extract_openssl_payload(backup_path, destination_path, salt, manifest):
    with Path(backup_path).open("rb") as source, Path(destination_path).open(
        "wb"
    ) as destination:
        source.seek(len(ENVELOPE_MAGIC) + SALT_SIZE)
        destination.write(OPENSSL_SALTED_MAGIC)
        destination.write(salt)
        remaining = manifest["ciphertext_size"]
        while remaining > 0:
            chunk = source.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                raise BackupError("Backup envelope is truncated.")
            destination.write(chunk)
            remaining -= len(chunk)
    os.chmod(destination_path, 0o600)


def _write_private_json(path, payload, *, no_clobber=False):
    path = Path(path)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temp_path = Path(temp_name)
    try:
        os.chmod(temp_path, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o600)
        if no_clobber:
            _publish_no_clobber(temp_path, path)
            temp_path = None
        else:
            os.replace(temp_path, path)
            temp_path = None
            _fsync_directory(path.parent)
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()


def _next_available_base(backup_dir, base):
    candidate = base
    counter = 1
    while (backup_dir / f"{candidate}.backup").exists() or (
        backup_dir / f"{candidate}.manifest.json"
    ).exists():
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


def _prune_orphan_backups_locked(backup_dir, referenced_backup_files):
    orphans = []
    try:
        with os.scandir(backup_dir) as entries:
            for entry in entries:
                if not (
                    entry.name.startswith("homecycle-")
                    and entry.name.endswith(".backup")
                ):
                    continue
                if entry.name in referenced_backup_files:
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    raise BackupError(
                        f"Cannot inspect orphan backup {entry.name}: {exc}"
                    ) from exc
                if stat.S_ISLNK(info.st_mode):
                    raise BackupError(
                        f"Orphan backup file must not be a symlink: {entry.name}"
                    )
                if not stat.S_ISREG(info.st_mode):
                    raise BackupError(
                        f"Orphan backup file must be a regular file: {entry.name}"
                    )
                if stat.S_IMODE(info.st_mode) & 0o077:
                    raise BackupError(
                        f"Orphan backup file permissions must be private: {entry.name}"
                    )
                orphans.append(
                    (info.st_mtime_ns, entry.name, Path(backup_dir) / entry.name)
                )
    except OSError as exc:
        raise BackupError(f"Cannot inspect backup directory: {exc}") from exc
    if orphans and not referenced_backup_files:
        orphans.sort(key=lambda item: (item[0], item[1]), reverse=True)
        orphans = orphans[1:]
    removed = []
    for _, name, path in sorted(orphans, key=lambda item: item[1]):
        try:
            path.unlink()
        except OSError as exc:
            raise BackupError(
                f"Cannot remove orphan backup {name}: {exc}"
            ) from exc
        removed.append(name)
    return removed


def _prune_backups_locked(
    backup_dir,
    *,
    keep_count,
    keep_days,
    now,
):
    entries = []
    for manifest_path in sorted(_list_manifest_paths(backup_dir)):
        manifest = load_manifest(manifest_path)
        created_at = parse_utc(manifest["created_at"])
        backup_file_name = manifest["backup_file"]
        backup_path = _require_private_regular_file(
            backup_dir / backup_file_name,
            "Backup file",
        )
        entries.append(
            {
                "manifest_path": manifest_path,
                "backup_path": backup_path,
                "backup_file": backup_file_name,
                "created_at": created_at,
                "name": manifest_path.name,
            }
        )
    entries.sort(
        key=lambda entry: (entry["created_at"], entry["name"]),
        reverse=True,
    )
    keep_names = set()
    for index, entry in enumerate(entries):
        age = now - entry["created_at"]
        if index < keep_count and age <= timedelta(days=keep_days):
            keep_names.add(entry["name"])
    if entries and not keep_names:
        keep_names.add(entries[0]["name"])
    kept_backup_files = {
        entry["backup_file"] for entry in entries if entry["name"] in keep_names
    }
    removed = []
    for entry in entries:
        if entry["name"] in keep_names:
            continue
        entry["manifest_path"].unlink(missing_ok=True)
        if entry["backup_file"] not in kept_backup_files:
            entry["backup_path"].unlink(missing_ok=True)
        removed.append(entry["name"])
    orphans_removed = _prune_orphan_backups_locked(
        backup_dir,
        kept_backup_files,
    )
    if removed or orphans_removed:
        _fsync_directory(backup_dir)
    return {
        "kept": sorted(keep_names),
        "removed": sorted(removed),
        "orphans_removed": sorted(orphans_removed),
    }


def prune_backups(
    backup_dir,
    *,
    keep_count=DEFAULT_RETENTION_COUNT,
    keep_days=DEFAULT_RETENTION_DAYS,
    now=None,
):
    if keep_count < 1 or keep_days < 1:
        raise BackupError("Retention count and days must both be at least 1.")
    backup_dir = _require_private_directory(backup_dir, "Backup directory")
    now = now or utc_now()
    if now.tzinfo is None:
        raise BackupError("Backup timestamp must be timezone-aware.")
    with _private_lock(backup_dir / BACKUP_LOCK_NAME, "Backup lock"):
        return _prune_backups_locked(
            backup_dir,
            keep_count=keep_count,
            keep_days=keep_days,
            now=now,
        )


def create_backup(
    database_path,
    backup_dir,
    key_file,
    *,
    retention_count=DEFAULT_RETENTION_COUNT,
    retention_days=DEFAULT_RETENTION_DAYS,
    now=None,
):
    if retention_count < 1 or retention_days < 1:
        raise BackupError("Retention count and days must both be at least 1.")
    database_path = Path(database_path)
    backup_dir = Path(backup_dir)
    key_file = Path(key_file)
    if database_path.is_symlink() or not database_path.is_file():
        raise BackupError(f"Database file not found: {database_path}")
    backup_dir = _require_private_directory(
        backup_dir,
        "Backup directory",
        create=True,
    )
    key_material, mac_key = load_key_material(key_file)
    now = now or utc_now()
    if now.tzinfo is None:
        raise BackupError("Backup timestamp must be timezone-aware.")
    with _private_lock(backup_dir / BACKUP_LOCK_NAME, "Backup lock"):
        return _create_backup_locked(
            database_path,
            backup_dir,
            key_material,
            mac_key,
            retention_count=retention_count,
            retention_days=retention_days,
            now=now,
        )


def _create_backup_locked(
    database_path,
    backup_dir,
    key_material,
    mac_key,
    *,
    retention_count,
    retention_days,
    now,
):
    temp_root = Path(
        tempfile.mkdtemp(prefix=".homecycle-backup-", dir=backup_dir)
    )
    os.chmod(temp_root, 0o700)
    final_backup = None
    final_manifest = None
    committed = False
    try:
        plain_path = temp_root / "snapshot.sqlite3"
        cipher_path = temp_root / "snapshot.openssl"
        create_sqlite_snapshot(database_path, plain_path)
        sqlite_meta = inspect_sqlite_database(
            plain_path,
            integrity_check=True,
            foreign_key_check=True,
        )
        plaintext_sha256, plaintext_size = sha256_file(plain_path)
        _openssl_encrypt(plain_path, cipher_path, key_material)
        os.chmod(cipher_path, 0o600)
        salt = _parse_openssl_salted_header(cipher_path)

        timestamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        base = _next_available_base(backup_dir, f"homecycle-{timestamp}")
        final_backup = backup_dir / f"{base}.backup"
        final_manifest = backup_dir / f"{base}.manifest.json"
        temp_envelope = None
        try:
            descriptor, temp_envelope_name = tempfile.mkstemp(
                prefix=f".{final_backup.name}.",
                suffix=".tmp",
                dir=backup_dir,
            )
            os.close(descriptor)
            temp_envelope = Path(temp_envelope_name)
            os.chmod(temp_envelope, 0o600)
            ciphertext_hash = hashlib.sha256()
            envelope_hash = hashlib.sha256()
            mac = hmac.new(mac_key, digestmod=hashlib.sha256)
            ciphertext_size = 0
            envelope_size = 0
            with temp_envelope.open("wb") as output:
                output.write(ENVELOPE_MAGIC)
                envelope_hash.update(ENVELOPE_MAGIC)
                mac.update(ENVELOPE_MAGIC)
                envelope_size += len(ENVELOPE_MAGIC)
                output.write(salt)
                envelope_hash.update(salt)
                mac.update(salt)
                envelope_size += len(salt)
                with cipher_path.open("rb") as ciphertext:
                    ciphertext.seek(len(OPENSSL_SALTED_MAGIC) + SALT_SIZE)
                    while True:
                        chunk = ciphertext.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        output.write(chunk)
                        envelope_hash.update(chunk)
                        mac.update(chunk)
                        ciphertext_hash.update(chunk)
                        ciphertext_size += len(chunk)
                        envelope_size += len(chunk)
                mac_digest = mac.digest()
                output.write(mac_digest)
                envelope_hash.update(mac_digest)
                envelope_size += len(mac_digest)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(temp_envelope, 0o600)
            _publish_no_clobber(temp_envelope, final_backup)
            temp_envelope = None
        finally:
            if temp_envelope is not None and temp_envelope.exists():
                temp_envelope.unlink(missing_ok=True)

        manifest = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "created_at": format_utc(now),
            "source_database": database_path.name,
            "backup_file": final_backup.name,
            "plaintext_size": plaintext_size,
            "plaintext_sha256": plaintext_sha256,
            "envelope_size": envelope_size,
            "envelope_sha256": envelope_hash.hexdigest(),
            "ciphertext_size": ciphertext_size,
            "ciphertext_sha256": ciphertext_hash.hexdigest(),
            "salt_hex": salt.hex(),
            "hmac_sha256": mac_digest.hex(),
            "envelope": {
                "magic": ENVELOPE_MAGIC.decode("ascii").strip(),
                "version": BACKUP_VERSION,
                "cipher": ENVELOPE_CIPHER,
                "kdf": ENVELOPE_KDF,
                "pbkdf2_iterations": PBKDF2_ITERATIONS,
                "digest": ENVELOPE_DIGEST,
                "mac": ENVELOPE_MAC,
            },
            "sqlite": sqlite_meta,
        }
        _write_private_json(final_manifest, manifest, no_clobber=True)
        committed = True
        # A failure after commit leaves this new backup/manifest in place and
        # surfaces an error so the operator can inspect/retry pruning.
        pruned = _prune_backups_locked(
            backup_dir,
            keep_count=retention_count,
            keep_days=retention_days,
            now=now,
        )
        return {
            "status": "ok",
            "backup_file": str(final_backup),
            "manifest": str(final_manifest),
            "created_at": manifest["created_at"],
            "envelope_size": envelope_size,
            "plaintext_size": plaintext_size,
            "sqlite": sqlite_meta,
            "pruned": pruned["removed"],
            "orphans_removed": pruned["orphans_removed"],
        }
    except Exception:
        if not committed:
            if final_backup is not None and final_backup.exists():
                final_backup.unlink(missing_ok=True)
            if final_manifest is not None and final_manifest.exists():
                final_manifest.unlink(missing_ok=True)
        raise
    finally:
        if temp_root.exists():
            shutil.rmtree(temp_root, ignore_errors=True)


def _verify_restored_metadata(actual, expected):
    for key in ("user_version", "schema_sha256", "migration_count"):
        if actual.get(key) != expected.get(key):
            raise BackupError(
                f"Restored SQLite {key} does not match the backup manifest."
            )
    if "latest_migration" in expected and actual.get(
        "latest_migration"
    ) != expected.get("latest_migration"):
        raise BackupError(
            "Restored SQLite latest_migration does not match the backup manifest."
        )


def _unique_side_path(path, timestamp):
    candidate = path.with_name(f"{path.name}.replaced-{timestamp}")
    counter = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = path.with_name(f"{path.name}.replaced-{timestamp}-{counter}")
        counter += 1
    return candidate


def _validate_posix_id(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise BackupError(f"{label} must be an integer id.")
    if not 0 <= value <= MAX_POSIX_ID:
        raise BackupError(f"{label} must be between 0 and {MAX_POSIX_ID}.")
    return value


def _resolve_owner_id(owner):
    if owner is None:
        return None
    if isinstance(owner, (int, bool)):
        return _validate_posix_id(owner, "Owner uid")
    value = str(owner).strip()
    if not value:
        raise BackupError("Owner must not be empty.")
    if value.lstrip("+-").isdigit():
        return _validate_posix_id(int(value), "Owner uid")
    try:
        return _validate_posix_id(pwd.getpwnam(value).pw_uid, "Owner uid")
    except KeyError as exc:
        raise BackupError(f"Unknown owner: {value}") from exc


def _resolve_group_id(group):
    if group is None:
        return None
    if isinstance(group, (int, bool)):
        return _validate_posix_id(group, "Group gid")
    value = str(group).strip()
    if not value:
        raise BackupError("Group must not be empty.")
    if value.lstrip("+-").isdigit():
        return _validate_posix_id(int(value), "Group gid")
    try:
        return _validate_posix_id(grp.getgrnam(value).gr_gid, "Group gid")
    except KeyError as exc:
        raise BackupError(f"Unknown group: {value}") from exc


def _remove_path(path):
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            for child in list(path.iterdir()):
                _remove_path(child)
            path.rmdir()
    except OSError as exc:
        logger.warning(
            "Could not remove restore temporary path %s: %s",
            path,
            exc,
        )


def _collect_existing_target_paths(target):
    sidecars = [
        Path(f"{target}-wal"),
        Path(f"{target}-shm"),
        Path(f"{target}-journal"),
    ]
    existing = []
    for path in [target, *sidecars]:
        if path.exists() or path.is_symlink():
            if path.is_symlink():
                raise BackupError(f"Refusing to replace symlink path: {path}")
            if not path.is_file():
                raise BackupError(f"Refusing to replace non-regular path: {path}")
            existing.append(path)
    return existing


def restore_backup(
    backup_file,
    manifest_file,
    key_file,
    database_path,
    *,
    force=False,
    owner=None,
    group=None,
):
    backup_path = Path(backup_file)
    manifest_path = Path(manifest_file)
    target = Path(database_path)
    requested_uid = _resolve_owner_id(owner)
    requested_gid = _resolve_group_id(group)
    manifest = load_manifest(manifest_path)
    if backup_path.name != manifest["backup_file"]:
        raise BackupError(
            "Selected backup file does not match manifest backup_file."
        )
    key_material, mac_key = load_key_material(key_file)
    verified = verify_envelope(manifest, backup_path, mac_key=mac_key)
    salt = verified["salt"]

    if target.parent.is_symlink() or not target.parent.is_dir():
        raise BackupError(f"Target database directory does not exist: {target.parent}")
    with _private_lock(target.parent / RESTORE_LOCK_NAME, "Restore lock"):
        return _restore_backup_locked(
            backup_path=backup_path,
            manifest_path=manifest_path,
            target=target,
            manifest=manifest,
            key_material=key_material,
            salt=salt,
            force=force,
            requested_uid=requested_uid,
            requested_gid=requested_gid,
        )


def _restore_backup_locked(
    *,
    backup_path,
    manifest_path,
    target,
    manifest,
    key_material,
    salt,
    force,
    requested_uid,
    requested_gid,
):
    existing = _collect_existing_target_paths(target)
    if existing and not force:
        raise BackupError(
            "Target database or sidecar files exist; stop the service and pass --force to replace them."
        )
    original_target_stat = None
    if target in existing:
        try:
            original_target_stat = target.lstat()
        except OSError as exc:
            raise BackupError(f"Cannot inspect target ownership: {exc}") from exc

    temp_root = Path(
        tempfile.mkdtemp(
            prefix=f".{target.name}.restore-",
            dir=target.parent,
        )
    )
    os.chmod(temp_root, 0o700)
    temp_target = None
    moved = []
    target_placed = False
    try:
        salted_path = temp_root / "snapshot.openssl"
        plain_path = temp_root / "snapshot.sqlite3"
        extract_openssl_payload(backup_path, salted_path, salt, manifest)
        _openssl_decrypt(salted_path, plain_path, key_material)
        os.chmod(plain_path, 0o600)
        plaintext_sha256, plaintext_size = sha256_file(plain_path)
        if (
            plaintext_size != manifest["plaintext_size"]
            or plaintext_sha256 != manifest["plaintext_sha256"]
        ):
            raise BackupError("Decrypted SQLite plaintext hash does not match manifest.")
        sqlite_meta = inspect_sqlite_database(
            plain_path,
            integrity_check=True,
            foreign_key_check=True,
        )
        _verify_restored_metadata(sqlite_meta, manifest["sqlite"])

        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.restore-file-",
            dir=target.parent,
        )
        os.chmod(temp_name, 0o600)
        temp_target = Path(temp_name)
        with os.fdopen(descriptor, "wb") as output, plain_path.open(
            "rb"
        ) as source:
            shutil.copyfileobj(source, output, CHUNK_SIZE)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temp_target, 0o600)

        existing = _collect_existing_target_paths(target)
        if existing and not force:
            raise BackupError(
                "Target database or sidecar files appeared before restore; stop the service and pass --force to replace them."
            )
        desired_target_stat = original_target_stat
        if desired_target_stat is None and target in existing:
            try:
                desired_target_stat = target.lstat()
            except OSError as exc:
                raise BackupError(f"Cannot inspect target ownership: {exc}") from exc
        desired_uid = (
            requested_uid
            if requested_uid is not None
            else (
                desired_target_stat.st_uid
                if desired_target_stat is not None
                else os.geteuid()
            )
        )
        desired_gid = (
            requested_gid
            if requested_gid is not None
            else (
                desired_target_stat.st_gid
                if desired_target_stat is not None
                else os.getegid()
            )
        )
        temp_stat = temp_target.lstat()
        if temp_stat.st_uid != desired_uid or temp_stat.st_gid != desired_gid:
            try:
                os.chown(temp_target, desired_uid, desired_gid)
            except (OSError, OverflowError, ValueError) as exc:
                raise BackupError(
                    f"Cannot set restored database ownership: {exc}"
                ) from exc
            temp_stat = temp_target.lstat()
            if temp_stat.st_uid != desired_uid or temp_stat.st_gid != desired_gid:
                raise BackupError(
                    "Restored database ownership does not match requested ownership."
                )

        timestamp = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
        for path in existing:
            destination = _unique_side_path(path, timestamp)
            os.replace(path, destination)
            moved.append((destination, path))
            os.chmod(destination, 0o600)
        os.replace(temp_target, target)
        temp_target = None
        target_placed = True
        os.chmod(target, 0o600)
        _fsync_directory(target.parent)
        final_stat = target.lstat()
        if final_stat.st_uid != desired_uid or final_stat.st_gid != desired_gid:
            raise BackupError(
                "Restored database ownership does not match the expected ownership."
            )
        restored_meta = inspect_sqlite_database(
            target,
            integrity_check=True,
            foreign_key_check=True,
        )
        _verify_restored_metadata(restored_meta, manifest["sqlite"])
        return {
            "status": "restored",
            "database": str(target),
            "backup_file": str(backup_path),
            "manifest": str(manifest_path),
            "moved_aside": [str(destination) for destination, _ in moved],
            "owner_uid": desired_uid,
            "group_gid": desired_gid,
            "sqlite": restored_meta,
            "integrity": "ok",
        }
    except Exception:
        if target_placed and target.exists():
            try:
                target.unlink()
            except OSError:
                pass
        for destination, original in reversed(moved):
            try:
                os.replace(destination, original)
            except OSError:
                pass
        raise
    finally:
        if temp_target is not None:
            _remove_path(temp_target)
        _remove_path(temp_root)


# Lock ordering: backup create/prune take only the backup-directory lock;
# restore takes only the target-parent restore lock. They are never nested.
def _list_manifest_paths(backup_dir):
    manifests = []
    try:
        with os.scandir(backup_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(".manifest.json"):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    raise BackupError(
                        f"Cannot inspect backup manifest {entry.name}: {exc}"
                    ) from exc
                if stat.S_ISLNK(info.st_mode):
                    raise BackupError(
                        f"Backup manifest must not be a symlink: {entry.name}"
                    )
                if not stat.S_ISREG(info.st_mode):
                    raise BackupError(
                        f"Backup manifest must be a regular file: {entry.name}"
                    )
                manifests.append(Path(backup_dir) / entry.name)
    except OSError as exc:
        raise BackupError(f"Cannot inspect backup directory: {exc}") from exc
    return manifests


def check_health(
    database_path,
    backup_dir,
    *,
    max_backup_age_hours=DEFAULT_MAX_BACKUP_AGE_HOURS,
    min_disk_free_mb=DEFAULT_MIN_DISK_FREE_MB,
    key_file=None,
    now=None,
):
    if max_backup_age_hours <= 0:
        raise BackupError("max_backup_age_hours must be greater than 0.")
    if min_disk_free_mb < 0:
        raise BackupError("min_disk_free_mb must not be negative.")
    now = now or utc_now()
    if now.tzinfo is None:
        raise BackupError("Health check timestamp must be timezone-aware.")
    errors = []
    degradations = []
    report = {
        "status": "ok",
        "exit_code": EXIT_OK,
        "database": {"path": str(database_path), "ok": False},
        "backup": {"path": str(backup_dir), "ok": False},
        "disk": {"ok": False},
        "issues": [],
    }

    try:
        quick_check_sqlite_database(database_path)
        report["database"].update({"ok": True, "quick_check": "ok"})
    except (BackupError, OSError) as exc:
        message = f"database: {exc}"
        errors.append(message)
        report["database"].update({"ok": False, "error": str(exc)})

    backup_path = Path(backup_dir)
    mac_key = None
    try:
        if key_file is not None:
            _, mac_key = load_key_material(key_file)
        backup_dir_path = _require_private_directory(
            backup_path,
            "Backup directory",
        )
        manifests = _list_manifest_paths(backup_dir_path)
        if not manifests:
            message = "backup: no backup manifests found"
            degradations.append(message)
            report["backup"].update(
                {"ok": False, "fresh": False, "path": str(backup_path)}
            )
        else:
            loaded = []
            for manifest_path in manifests:
                manifest = load_manifest(manifest_path)
                created_at = parse_utc(manifest["created_at"])
                loaded.append((created_at, manifest_path.name, manifest_path, manifest))
            loaded.sort(key=lambda item: (item[0], item[1]), reverse=True)
            created_at, latest_manifest_name, latest_manifest, manifest = loaded[0]
            backup_file = backup_dir_path / manifest["backup_file"]
            verify_envelope(manifest, backup_file, mac_key=mac_key)
            age_seconds = (now - created_at).total_seconds()
            if age_seconds < -300:
                raise BackupError("Latest backup timestamp is in the future.")
            fresh = age_seconds <= max_backup_age_hours * 3600
            if not fresh:
                message = (
                    f"backup: latest backup is older than {max_backup_age_hours} hours"
                )
                degradations.append(message)
            report["backup"].update(
                {
                    "ok": fresh,
                    "fresh": fresh,
                    "path": str(backup_path),
                    "latest_manifest": latest_manifest_name,
                    "latest_backup": backup_file.name,
                    "created_at": manifest["created_at"],
                    "age_seconds": int(age_seconds),
                    "hashes_verified": True,
                    "hmac_verified": mac_key is not None,
                }
            )
    except (BackupError, OSError) as exc:
        message = f"backup: {exc}"
        errors.append(message)
        report["backup"].update(
            {
                "ok": False,
                "fresh": False,
                "path": str(backup_path),
                "error": str(exc),
            }
        )

    disk_target = backup_path if backup_path.exists() else backup_path.parent
    if not disk_target.exists():
        disk_target = Path(database_path).parent
    try:
        usage = shutil.disk_usage(disk_target)
        free_mb = usage.free // (1024 * 1024)
        disk_ok = free_mb >= min_disk_free_mb
        if not disk_ok:
            degradations.append(
                f"disk: free space {free_mb} MiB is below threshold {min_disk_free_mb} MiB"
            )
        report["disk"] = {
            "ok": disk_ok,
            "path": str(disk_target),
            "free_mb": free_mb,
            "min_free_mb": min_disk_free_mb,
        }
    except OSError as exc:
        errors.append(f"disk: {exc}")
        report["disk"] = {"ok": False, "error": str(exc)}

    for message in errors:
        report["issues"].append({"level": "error", "message": message})
    for message in degradations:
        report["issues"].append({"level": "degraded", "message": message})
    if errors:
        report["status"] = "error"
        report["exit_code"] = EXIT_ERROR
    elif degradations:
        report["status"] = "degraded"
        report["exit_code"] = EXIT_DEGRADED
    return report["exit_code"], report
