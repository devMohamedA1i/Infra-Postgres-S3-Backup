"""Encrypted pg_dump backups to S3 with restore checks."""

from __future__ import annotations

import hashlib
import hmac
import os
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def build_pg_dump_command(database_url, output_path):
    return ["pg_dump", "--format=custom", "--file", str(output_path), database_url]


def build_restore_list_command(path):
    return ["pg_restore", "--list", str(path)]


def encrypt_file(input_path, output_path, key):
    nonce = os.urandom(12)
    plaintext = Path(input_path).read_bytes()
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, None)
    Path(output_path).write_bytes(nonce + ciphertext)
    return Path(output_path)


def decrypt_file(input_path, output_path, key):
    payload = Path(input_path).read_bytes()
    nonce, ciphertext = payload[:12], payload[12:]
    plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
    Path(output_path).write_bytes(plaintext)
    return Path(output_path)


@dataclass(frozen=True, slots=True)
class BackupObject:
    key: str
    size: int
    last_modified: str = ""

    def to_dict(self):
        return {"key": self.key, "size": self.size, "last_modified": self.last_modified}


def s3_sign(
    host, service, region, method, canonical_uri, payload_hash, access_key, secret_key, now
):
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    date_stamp = timestamp[:8]
    headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{timestamp}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join(
        [method.upper(), canonical_uri, "", headers, signed_headers, payload_hash]
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            timestamp,
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )

    def sign(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k_date = sign(("AWS4" + secret_key).encode(), date_stamp)
    k_region = sign(k_date, region)
    k_service = sign(k_region, service)
    k_signing = sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    ), timestamp


class S3BackupClient:
    def __init__(
        self,
        bucket,
        region="us-east-1",
        endpoint="https://s3.amazonaws.com",
        access_key="",
        secret_key="",
        transport=None,
        timeout=120.0,
    ):
        self.bucket = bucket
        self.region = region
        self.endpoint = endpoint.rstrip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.transport = transport
        self.timeout = timeout

    def _url(self, key=""):
        return f"{self.endpoint}/{self.bucket}" + (f"/{quote(key, safe='/')}" if key else "")

    def _headers(self, method, key, body=b""):
        from urllib.parse import urlparse

        host = urlparse(self.endpoint).netloc
        payload_hash = hashlib.sha256(body).hexdigest()
        canonical_uri = f"/{self.bucket}" + (f"/{quote(key, safe='/')}" if key else "")
        auth, timestamp = s3_sign(
            host,
            "s3",
            self.region,
            method,
            canonical_uri,
            payload_hash,
            self.access_key,
            self.secret_key,
            None,
        )
        return {
            "authorization": auth,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": timestamp,
            "host": host,
        }

    async def put_object(self, key, data):
        async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout) as client:
            response = await client.put(
                self._url(key), content=data, headers=self._headers("PUT", key, data)
            )
            if response.status_code >= 400:
                raise RuntimeError(f"S3 PUT failed: HTTP {response.status_code}")
            return response.status_code

    async def list_objects(self, prefix=""):
        async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout) as client:
            response = await client.get(
                self._url(), params={"prefix": prefix}, headers=self._headers("GET", "")
            )
            if response.status_code >= 400:
                raise RuntimeError(f"S3 LIST failed: HTTP {response.status_code}")
        root = ET.fromstring(response.content)
        ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
        objects = []
        for item in root.findall("s3:Contents", ns):
            key_el = item.find("s3:Key", ns)
            size_el = item.find("s3:Size", ns)
            modified_el = item.find("s3:LastModified", ns)
            if key_el is not None:
                objects.append(
                    BackupObject(
                        key_el.text or "",
                        int(size_el.text) if size_el is not None and size_el.text else 0,
                        modified_el.text if modified_el is not None and modified_el.text else "",
                    )
                )
        return sorted(objects, key=lambda o: o.key)

    async def delete_object(self, key):
        async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout) as client:
            response = await client.delete(self._url(key), headers=self._headers("DELETE", key))
            if response.status_code >= 400:
                raise RuntimeError(f"S3 DELETE failed: HTTP {response.status_code}")
            return response.status_code


@dataclass(frozen=True, slots=True)
class BackupResult:
    key: str
    local_encrypted: str
    size: int

    def to_dict(self):
        return {"key": self.key, "local_encrypted": self.local_encrypted, "size": self.size}


async def run_backup(
    database_url, bucket, prefix, key, client, work_dir=".", runner=subprocess.run, now=None
):
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    object_key = f"{prefix.rstrip('/')}/db-{stamp}.dump.enc"
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    raw_path = work / f"db-{stamp}.dump"
    enc_path = work / f"db-{stamp}.dump.enc"
    result = runner(
        build_pg_dump_command(database_url, raw_path), capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr or "pg_dump failed")
    encrypt_file(raw_path, enc_path, key)
    await client.put_object(object_key, enc_path.read_bytes())
    return BackupResult(object_key, str(enc_path), enc_path.stat().st_size)


async def prune_backups(client, prefix, keep=7):
    objects = await client.list_objects(prefix)
    ordered = sorted(objects, key=lambda o: o.key, reverse=True)
    deleted = []
    for obj in ordered[int(keep) :]:
        await client.delete_object(obj.key)
        deleted.append(obj.key)
    return deleted


def restore_check(encrypted_path, key, runner=subprocess.run):
    raw_path = Path(str(encrypted_path) + ".decrypted")
    decrypt_file(encrypted_path, raw_path, key)
    result = runner(
        build_restore_list_command(raw_path), capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr or "pg_restore --list failed")
    return {
        "decrypted": str(raw_path),
        "entries": len([line for line in result.stdout.splitlines() if line.strip()]),
    }
