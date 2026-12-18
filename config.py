from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    STORAGE_PUBLIC_URL: str = Field(
        validation_alias=AliasChoices(
            "STORAGE_PUBLIC_URL",
            "MODEL_PUBLIC_URL",
            "R2_PUBLIC_URL",
            "MINIO_PUBLIC_URL",
        )
    )
    STORAGE_ENDPOINT: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "STORAGE_ENDPOINT",
            "R2_ENDPOINT",
            "MINIO_ENDPOINT",
        ),
    )
    STORAGE_ACCESS_KEY: str = Field(
        validation_alias=AliasChoices(
            "STORAGE_ACCESS_KEY",
            "R2_ACCESS_KEY",
            "MINIO_ACCESS_KEY",
            "AWS_ACCESS_KEY_ID",
        )
    )
    STORAGE_SECRET_KEY: str = Field(
        validation_alias=AliasChoices(
            "STORAGE_SECRET_KEY",
            "R2_SECRET_KEY",
            "MINIO_SECRET_KEY",
            "AWS_SECRET_ACCESS_KEY",
        )
    )
    STORAGE_PORT: Optional[int] = Field(
        default=None,
        validation_alias=AliasChoices(
            "STORAGE_PORT",
            "R2_PORT",
            "MINIO_PORT",
        ),
    )
    STORAGE_BUCKET: str = Field(
        validation_alias=AliasChoices(
            "STORAGE_BUCKET",
            "R2_BUCKET",
            "MINIO_BUCKET",
        )
    )
    STORAGE_USE_SSL: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "STORAGE_USE_SSL",
            "R2_USE_SSL",
            "MINIO_USE_SSL",
        ),
    )
    STORAGE_REGION: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "STORAGE_REGION",
            "R2_REGION",
            "AWS_REGION",
            "MINIO_REGION",
        ),
    )
    STORAGE_PUBLIC_URL_INCLUDE_BUCKET: Optional[bool] = Field(
        default=None,
        validation_alias=AliasChoices(
            "STORAGE_PUBLIC_URL_INCLUDE_BUCKET",
            "MINIO_PUBLIC_URL_INCLUDE_BUCKET",
        ),
    )
    STORAGE_ADDRESSING_STYLE: Literal["auto", "path", "virtual"] = Field(
        default="auto",
        validation_alias=AliasChoices("STORAGE_ADDRESSING_STYLE"),
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator(
        "STORAGE_ENDPOINT",
        "STORAGE_PORT",
        "STORAGE_REGION",
        "STORAGE_PUBLIC_URL_INCLUDE_BUCKET",
        mode="before",
    )
    @classmethod
    def empty_str_to_none(cls, v):
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @property
    def is_r2(self) -> bool:
        endpoint = (self.STORAGE_ENDPOINT or "").lower()
        public_url = self.STORAGE_PUBLIC_URL.lower()
        return "r2.cloudflarestorage.com" in endpoint or ".r2.dev" in public_url

    @property
    def endpoint_url(self) -> Optional[str]:
        if not self.STORAGE_ENDPOINT:
            return None

        endpoint = self.STORAGE_ENDPOINT.strip().rstrip("/")
        if endpoint.startswith("http://") or endpoint.startswith("https://"):
            parsed = urlparse(endpoint)
            if self.STORAGE_PORT and parsed.port is None:
                is_default_port = (
                    (parsed.scheme == "https" and self.STORAGE_PORT == 443)
                    or (parsed.scheme == "http" and self.STORAGE_PORT == 80)
                )
                if not is_default_port:
                    return f"{endpoint}:{self.STORAGE_PORT}"
            return endpoint

        protocol = "https" if self.STORAGE_USE_SSL else "http"
        if self.STORAGE_PORT is not None:
            is_default_port = (
                (protocol == "https" and self.STORAGE_PORT == 443)
                or (protocol == "http" and self.STORAGE_PORT == 80)
            )
            if not is_default_port:
                return f"{protocol}://{endpoint}:{self.STORAGE_PORT}"
        return f"{protocol}://{endpoint}"

    @property
    def region_name(self) -> str:
        if self.STORAGE_REGION:
            return self.STORAGE_REGION
        return "auto" if self.is_r2 else "us-east-1"

    @property
    def public_url_includes_bucket(self) -> bool:
        if self.STORAGE_PUBLIC_URL_INCLUDE_BUCKET is not None:
            return self.STORAGE_PUBLIC_URL_INCLUDE_BUCKET
        if self.is_r2:
            return False
        parsed_public = urlparse(self.STORAGE_PUBLIC_URL)
        host = (parsed_public.hostname or "").lower()
        if host.startswith(f"{self.STORAGE_BUCKET.lower()}."):
            return False
        return True


settings = Settings()