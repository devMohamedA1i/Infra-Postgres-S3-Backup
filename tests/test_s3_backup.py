import asyncio

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from infra_postgres_s3_backup import S3BackupClient, decrypt_file, encrypt_file, prune_backups
from infra_postgres_s3_backup.cli import build_parser

KEY = AESGCM.generate_key(bit_length=256)


def test_encrypt_roundtrip(tmp_path):
    src = tmp_path / "db.dump"
    enc = tmp_path / "db.enc"
    out = tmp_path / "restored.dump"
    src.write_bytes(b"postgres bytes")
    encrypt_file(src, enc, KEY)
    decrypt_file(enc, out, KEY)
    assert out.read_bytes() == b"postgres bytes"
    assert b"postgres" not in enc.read_bytes()


def test_s3_put_list_delete_mock():
    store = {}

    def handler(request):
        if request.method == "PUT":
            store[str(request.url)] = request.content
            return httpx.Response(200)
        if request.method == "DELETE":
            store.pop(str(request.url), None)
            return httpx.Response(204)
        body = """<?xml version=\"1.0\" encoding=\"UTF-8\"?><ListBucketResult xmlns=\"http://s3.amazonaws.com/doc/2006-03-01/\"><Contents><Key>postgres/db1.enc</Key><Size>12</Size><LastModified>2026-01-01T00:00:00Z</LastModified></Contents><Contents><Key>postgres/db2.enc</Key><Size>9</Size></Contents></ListBucketResult>"""
        return httpx.Response(200, content=body.encode())

    async def scenario():
        client = S3BackupClient(
            "backups", access_key="AK", secret_key="SK", transport=httpx.MockTransport(handler)
        )
        await client.put_object("postgres/db1.enc", b"hello world!")
        objects = await client.list_objects("postgres")
        assert [o.key for o in objects] == ["postgres/db1.enc", "postgres/db2.enc"]
        deleted = await prune_backups(client, "postgres", keep=1)
        assert deleted == ["postgres/db1.enc"]

    asyncio.run(scenario())


def test_cli_parser():
    args = build_parser().parse_args(
        ["backup", "--database-url", "postgres://x", "--bucket", "b", "--key-file", "k"]
    )
    assert args.bucket == "b"
    assert args.prefix == "postgres"
