"""Worker-only configuration; importing this module never activates processing."""

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Literal


class AudioSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=True)

    AUDIO_ANALYTICS_ENABLED: bool = False
    AUDIO_MODEL_PATH: str = ""
    AUDIO_THREADS: int = Field(default=1, ge=1, le=2)
    AUDIO_DENOISE: bool = False
    AUDIO_ASR_MODE: Literal["batched", "context_chunks"] = "batched"
    AUDIO_BATCH_SIZE: int = Field(default=4, ge=1, le=4)
    AUDIO_MIN_SNR_DB: float = Field(default=10.0, ge=0, le=40, allow_inf_nan=False)
    AUDIO_JOB_TIMEOUT_SEC: int = Field(default=600, ge=30, le=1800)
    AUDIO_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=5)
    AUDIO_MIN_HOST_AVAILABLE_MIB: int = Field(default=0, ge=0, le=8192)
    AUDIO_ABORT_HOST_AVAILABLE_MIB: int = Field(default=0, ge=0, le=8192)
    DATABASE_URL: str = ""
    REDIS_URL: str = ""
    INTERVIEW_RECORDING_S3_BUCKET: str = ""
    INTERVIEW_RECORDING_S3_ENDPOINT: str = ""
    INTERVIEW_RECORDING_S3_REGION: str = "us-east-1"
    INTERVIEW_RECORDING_S3_ACCESS_KEY: str = ""
    INTERVIEW_RECORDING_S3_SECRET_KEY: str = ""
    INTERVIEW_RECORDING_S3_CA_BUNDLE: str = ""

    @model_validator(mode="after")
    def configured(self):
        if self.AUDIO_ABORT_HOST_AVAILABLE_MIB > self.AUDIO_MIN_HOST_AVAILABLE_MIB:
            raise ValueError("invalid_audio_memory_reserve")
        if self.AUDIO_ANALYTICS_ENABLED and not all(
            (
                self.AUDIO_MODEL_PATH,
                self.DATABASE_URL,
                self.REDIS_URL,
                self.INTERVIEW_RECORDING_S3_BUCKET,
                self.INTERVIEW_RECORDING_S3_ACCESS_KEY,
                self.INTERVIEW_RECORDING_S3_SECRET_KEY,
            )
        ):
            raise ValueError("audio_configuration_incomplete")
        return self
