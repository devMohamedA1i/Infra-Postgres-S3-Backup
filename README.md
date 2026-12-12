# infra-postgres-s3-backup

Scheduled encrypted `pg_dump` container logic pushing versioned backups to S3 with restore checks and retention pruning.

Built in Python for DevOps, application security, and backend infrastructure—container-ready, auditable, and tested offline.

## Problem

Backups that cannot be restored are liabilities. This tool encrypts dumps before upload, signs S3 requests, verifies restores with `pg_restore --list`, and prunes old objects.

## Quickstart

1. Install:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

`pg_dump` and `pg_restore` must be available on `PATH`; S3 credentials come from `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.

2. Create a backup:

```bash
infra-postgres-s3-backup backup --database-url "$DATABASE_URL" --bucket my-backups --prefix postgres --key-file ~/secrets/backup.key --json
```

3. Verify and prune:

```bash
infra-postgres-s3-backup restore-check db.dump.enc --key-file ~/secrets/backup.key
infra-postgres-s3-backup prune --bucket my-backups --keep 7
```

## Architecture

`pg_dump` writes a custom-format dump. AES-256-GCM encrypts it with a fresh nonce. S3 PUT/LIST/DELETE requests use SigV4 signing implemented with stdlib HMAC. Restore checks decrypt and run `pg_restore --list`.

## Usage

```python
from infra_postgres_s3_backup import S3BackupClient, encrypt_file, decrypt_file
```

CLI commands: `backup --database-url URL --bucket NAME --key-file PATH [--prefix PREFIX] [--endpoint URL] [--region REGION] [--work-dir PATH] [--json]`, `restore-check FILE --key-file PATH`, and `prune --bucket NAME [--prefix PREFIX] [--keep N] [--endpoint URL] [--region REGION] [--json]`.

## License

Apache-2.0. See [LICENSE](LICENSE).
