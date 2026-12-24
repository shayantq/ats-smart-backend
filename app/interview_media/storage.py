"""فایل‌های ضبط در bucket خصوصی با رمزنگاری سمت Object Storage نگه‌داری می‌شوند."""

import json
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.interview_media.provider import MediaUnavailable

ENCRYPTION_ALGORITHMS = frozenset({"AES256", "aws:kms", "aws:kms:dsse"})


class RecordingStorage:
    def __init__(self) -> None:
        self.bucket = settings.INTERVIEW_RECORDING_S3_BUCKET
        endpoint = settings.INTERVIEW_RECORDING_S3_ENDPOINT
        if (
            not self.bucket
            or not settings.INTERVIEW_RECORDING_S3_ACCESS_KEY
            or not settings.INTERVIEW_RECORDING_S3_SECRET_KEY
        ):
            raise MediaUnavailable("recording_storage_unavailable")
        if endpoint:
            url = urlsplit(endpoint)
            local = settings.ENVIRONMENT == "development" and url.hostname in {"localhost", "127.0.0.1", "minio"}
            if (
                not url.hostname
                or url.username
                or url.query
                or not (url.scheme == "https" or (local and url.scheme == "http"))
            ):
                raise MediaUnavailable("recording_storage_unavailable")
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

    def _check_bucket(self) -> None:
        rules = self.client.get_bucket_encryption(Bucket=self.bucket)["ServerSideEncryptionConfiguration"]["Rules"]
        if not rules or any(
            rule["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] not in ENCRYPTION_ALGORITHMS for rule in rules
        ):
            raise MediaUnavailable("recording_storage_encryption_required")
        if not settings.INTERVIEW_RECORDING_S3_ENDPOINT:
            block = self.client.get_public_access_block(Bucket=self.bucket)["PublicAccessBlockConfiguration"]
            if not all(
                block.get(flag)
                for flag in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
            ):
                raise MediaUnavailable("recording_storage_private_required")
        else:
            # S3-compatible: دسترسی ناشناس از طریق ACL یا policy مجاز نیست.
            grants = self.client.get_bucket_acl(Bucket=self.bucket).get("Grants", [])
            if any(grant.get("Grantee", {}).get("Type") == "Group" for grant in grants):
                raise MediaUnavailable("recording_storage_private_required")
            try:
                policy = json.loads(self.client.get_bucket_policy(Bucket=self.bucket)["Policy"])
            except ClientError as error:
                if error.response["Error"]["Code"] != "NoSuchBucketPolicy":
                    raise
            else:
                for statement in policy.get("Statement", []):
                    principal = statement.get("Principal")
                    aws_principal = principal.get("AWS", []) if isinstance(principal, dict) else []
                    if statement.get("Effect") == "Allow" and (
                        principal == "*" or aws_principal == "*" or "*" in aws_principal
                    ):
                        raise MediaUnavailable("recording_storage_private_required")

    async def check_bucket(self) -> None:
        await run_in_threadpool(self._check_bucket)

    def _verify_object(self, key: str) -> int:
        result = self.client.head_object(Bucket=self.bucket, Key=key)
        size = result.get("ContentLength", 0)
        if result.get("ServerSideEncryption") not in ENCRYPTION_ALGORITHMS or size <= 0:
            raise MediaUnavailable("recording_object_not_verified")
        return size

    async def verify_object(self, key: str) -> int:
        return await run_in_threadpool(self._verify_object, key)

    def _read_observation(self, key: str) -> bytes:
        self._check_bucket()
        head = self.client.head_object(Bucket=self.bucket, Key=key)
        size = head.get("ContentLength", 0)
        if head.get("ServerSideEncryption") not in ENCRYPTION_ALGORITHMS or not 0 < size <= 16 * 1024 * 1024:
            raise MediaUnavailable("audio_observation_not_verified")
        response = self.client.get_object(Bucket=self.bucket, Key=key, IfMatch=head["ETag"])
        with response["Body"] as body:
            content = body.read(size + 1)
        if len(content) != size:
            raise MediaUnavailable("audio_observation_size_mismatch")
        return content

    async def read_observation(self, key: str) -> bytes:
        return await run_in_threadpool(self._read_observation, key)

    async def save_manifest(self, key: str, manifest: dict) -> str:
        await self.check_bucket()
        await run_in_threadpool(
            self.client.put_object,
            Bucket=self.bucket,
            Key=key,
            Body=json.dumps(manifest, separators=(",", ":")).encode(),
            ContentType="application/json",
        )
        await self.verify_object(key)
        return f"s3://{self.bucket}/{key}"
