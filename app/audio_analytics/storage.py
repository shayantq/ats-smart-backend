"""Bounded transfers from a single private, encrypted S3 bucket."""

import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from typing import Protocol


class StorageSettings(Protocol):
    INTERVIEW_RECORDING_S3_ENDPOINT: str
    INTERVIEW_RECORDING_S3_BUCKET: str
    INTERVIEW_RECORDING_S3_REGION: str
    INTERVIEW_RECORDING_S3_ACCESS_KEY: str
    INTERVIEW_RECORDING_S3_SECRET_KEY: str
    INTERVIEW_RECORDING_S3_CA_BUNDLE: str


ENCRYPTION = {"AES256", "aws:kms", "aws:kms:dsse"}


class Rejected(ValueError):
    """Permanent rejection; codes are fixed and contain no input data."""


def object_key(reference: str, bucket: str, prefix: str) -> str:
    url = urlsplit(reference)
    key = url.path.removeprefix("/")
    if (
        url.scheme != "s3"
        or url.netloc != bucket
        or url.query
        or url.fragment
        or not key.startswith(prefix)
        or "\\" in key
        or any(part in {"", ".", ".."} for part in key.split("/"))
    ):
        raise Rejected("invalid_media_reference")
    return key


class ObjectStore:
    def __init__(self, settings: StorageSettings):
        endpoint = settings.INTERVIEW_RECORDING_S3_ENDPOINT
        if endpoint:
            url = urlsplit(endpoint)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
                or url.path not in {"", "/"}
            ):
                raise Rejected("invalid_storage_endpoint")
        self.bucket = settings.INTERVIEW_RECORDING_S3_BUCKET
        self.custom_endpoint = bool(endpoint)
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint or None,
            region_name=settings.INTERVIEW_RECORDING_S3_REGION,
            aws_access_key_id=settings.INTERVIEW_RECORDING_S3_ACCESS_KEY,
            aws_secret_access_key=settings.INTERVIEW_RECORDING_S3_SECRET_KEY,
            verify=settings.INTERVIEW_RECORDING_S3_CA_BUNDLE or True,
            config=Config(
                connect_timeout=3,
                read_timeout=8,
                retries={"total_max_attempts": 2},
                s3={"addressing_style": "path" if endpoint else "auto"},
            ),
        )

    def check_private(self):
        rules = self.client.get_bucket_encryption(Bucket=self.bucket)["ServerSideEncryptionConfiguration"]["Rules"]
        if not rules or any(r["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] not in ENCRYPTION for r in rules):
            raise Rejected("storage_encryption_required")
        if not self.custom_endpoint:
            block = self.client.get_public_access_block(Bucket=self.bucket)["PublicAccessBlockConfiguration"]
            if not all(
                block.get(k)
                for k in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
            ):
                raise Rejected("storage_private_required")
        grants = self.client.get_bucket_acl(Bucket=self.bucket).get("Grants", [])
        if any(g.get("Grantee", {}).get("Type") == "Group" for g in grants):
            raise Rejected("storage_private_required")
        try:
            statements = json.loads(self.client.get_bucket_policy(Bucket=self.bucket)["Policy"]).get("Statement", [])
        except ClientError as error:
            if error.response["Error"]["Code"] != "NoSuchBucketPolicy":
                raise
        else:
            for entry in statements:
                principal = entry.get("Principal")
                aws = principal.get("AWS", []) if isinstance(principal, dict) else []
                if entry.get("Effect") == "Allow" and (principal == "*" or aws == "*" or "*" in aws):
                    raise Rejected("storage_private_required")

    def download(self, key: str, destination: Path, limit: int, expected: int | None = None) -> str:
        head = self.client.head_object(Bucket=self.bucket, Key=key)
        size = head.get("ContentLength", 0)
        if head.get("ServerSideEncryption") not in ENCRYPTION or not 0 < size <= limit:
            raise Rejected("invalid_media_object")
        if expected is not None and size != expected:
            raise Rejected("media_size_mismatch")
        result = self.client.get_object(Bucket=self.bucket, Key=key, IfMatch=head["ETag"])
        digest, received = hashlib.sha256(), 0
        deadline = time.monotonic() + 90
        with result["Body"] as body, destination.open("xb") as target:
            while block := body.read(65536):
                if time.monotonic() > deadline:
                    raise TimeoutError("media_transfer_timeout")
                received += len(block)
                if received > size:
                    raise Rejected("media_size_mismatch")
                digest.update(block)
                target.write(block)
        if received != size:
            raise Rejected("media_size_mismatch")
        return digest.hexdigest()

    def write_result(self, key: str, content: bytes):
        if len(content) > 16 * 1024 * 1024:
            raise Rejected("result_too_large")
        self.client.put_object(Bucket=self.bucket, Key=key, Body=content, ContentType="application/json")
        head = self.client.head_object(Bucket=self.bucket, Key=key)
        if head.get("ServerSideEncryption") not in ENCRYPTION or head.get("ContentLength") != len(content):
            raise Rejected("result_storage_not_verified")

    def delete_result(self, key: str):
        self.client.delete_object(Bucket=self.bucket, Key=key)
