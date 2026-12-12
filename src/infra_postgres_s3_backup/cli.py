"""CLI for infra-postgres-s3-backup."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

from . import __version__
from .core import S3BackupClient, prune_backups, restore_check, run_backup


def build_parser():
    p = argparse.ArgumentParser(
        prog="infra-postgres-s3-backup",
        description="Scheduled encrypted pg_dump backups to S3 with restore checks.",
    )
    sub = p.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup", help="dump, encrypt, and upload one backup")
    b.add_argument("--database-url", required=True)
    b.add_argument("--bucket", required=True)
    b.add_argument("--prefix", default="postgres")
    b.add_argument("--key-file", type=Path, required=True)
    b.add_argument("--endpoint", default="https://s3.amazonaws.com")
    b.add_argument("--region", default="us-east-1")
    b.add_argument("--work-dir", type=Path, default=Path("."))
    b.add_argument("--json", action="store_true")
    r = sub.add_parser("restore-check", help="decrypt and pg_restore --list a backup")
    r.add_argument("backup", type=Path)
    r.add_argument("--key-file", type=Path, required=True)
    prune = sub.add_parser("prune", help="delete backups beyond the newest N")
    prune.add_argument("--bucket", required=True)
    prune.add_argument("--prefix", default="postgres")
    prune.add_argument("--keep", type=int, default=7)
    prune.add_argument("--endpoint", default="https://s3.amazonaws.com")
    prune.add_argument("--region", default="us-east-1")
    prune.add_argument("--json", action="store_true")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _key(path):
    raw = Path(path).read_text(encoding="utf-8").strip()
    try:
        key = base64.urlsafe_b64decode(raw.encode())
    except Exception:
        key = raw.encode()
    if len(key) != 32:
        raise ValueError("key file must contain a base64-encoded 32-byte key")
    return key


def _client(args):
    return S3BackupClient(
        args.bucket,
        region=args.region,
        endpoint=args.endpoint,
        access_key=os.environ.get("AWS_ACCESS_KEY_ID", ""),
        secret_key=os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
    )


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "restore-check":
            print(json.dumps(restore_check(args.backup, _key(args.key_file)), indent=2))
            return 0
        if args.command == "backup":
            result = asyncio.run(
                run_backup(
                    args.database_url,
                    args.bucket,
                    args.prefix,
                    _key(args.key_file),
                    _client(args),
                    args.work_dir,
                )
            )
            print(
                json.dumps(result.to_dict(), indent=2)
                if args.json
                else f"wrote s3://{args.bucket}/{result.key}"
            )
            return 0
        deleted = asyncio.run(prune_backups(_client(args), args.prefix, keep=args.keep))
        print(json.dumps({"deleted": deleted}) if args.json else f"deleted {len(deleted)} backups")
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
