"""All runtime configuration comes from environment variables (see .env.example)."""
from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone


def _env(name: str, default: str | None = None, required: bool = False) -> str | None:
    val = os.environ.get(name)
    if val is None or val == "":
        if required:
            raise SystemExit(f"Missing required environment variable: {name}")
        return default
    return val


def _bool(name: str, default: bool) -> bool:
    val = _env(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "y", "on")


def _int(name: str, default: int) -> int:
    val = _env(name)
    return default if val is None else int(val)


def _float(name: str, default: float) -> float:
    val = _env(name)
    return default if val is None else float(val)


def _list(name: str) -> list[str]:
    val = _env(name)
    if not val:
        return []
    return [v.strip() for v in val.split(",") if v.strip()]


ACCESS_POINT_ARN = re.compile(r"^(arn:aws[a-z-]*:s3:([a-z0-9-]+):(\d{12}):accesspoint/[A-Za-z0-9-]+)(?:/(.*))?$")


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split an S3 destination into (bucket, prefix). Accepts:

    s3://bucket/some/prefix
    s3://arn:aws:s3:<region>:<account>:accesspoint/<name>/some/prefix   (access point ARN)
    arn:aws:s3:<region>:<account>:accesspoint/<name>                    (without s3://)
    For an access point the "bucket" is the ARN itself, which boto3 accepts as Bucket.
    """
    uri = uri.strip()
    rest = uri[5:] if uri.startswith("s3://") else uri
    m = ACCESS_POINT_ARN.match(rest)
    if m:
        return m.group(1), (m.group(4) or "").strip("/")
    if not uri.startswith("s3://") or len(uri) <= 5:
        raise SystemExit(f"S3_URI must look like s3://bucket/prefix or an access point ARN, got: {uri!r}")
    bucket, _, prefix = rest.partition("/")
    if not bucket:
        raise SystemExit(f"S3_URI has no bucket: {uri!r}")
    return bucket, prefix.strip("/")


def join_prefix(prefix: str | None, folder: str | None) -> str:
    """The prefix every run goes under: <S3_URI prefix>/<S3_FOLDER>.

    The folder is always added, wherever S3_URI points (bucket root, a prefix or an access
    point), unless the URI already ends in that folder.
    """
    parts = [p for p in (prefix or "").strip("/").split("/") if p]
    folder = (folder or "").strip("/")
    if folder and (not parts or parts[-1] != folder):
        parts.append(folder)
    return "/".join(parts)


def access_point_region(bucket: str | None) -> str | None:
    m = ACCESS_POINT_ARN.match(bucket or "")
    return m.group(2) if m else None


def load_dotenv(path: str | None = None) -> str | None:
    """Load KEY=VALUE lines from .env into os.environ (existing variables win).

    Uses $ENV_FILE if set (and nothing else), else ./.env, else .env next to the package.
    Returns the path used.
    """
    explicit = path or os.environ.get("ENV_FILE")
    if explicit:  # an explicit file is the only one used (a missing one means "no .env")
        candidates = [explicit]
    else:
        candidates = [os.path.join(os.getcwd(), ".env"),
                      os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")]
    for cand in candidates:
        if not cand or not os.path.isfile(cand):
            continue
        with open(cand, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].lstrip()
                key, _, val = line.partition("=")
                key, val = key.strip(), val.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                    val = val[1:-1]
                elif " #" in val:
                    val = val.split(" #", 1)[0].rstrip()
                os.environ.setdefault(key, val)
        return cand
    return None


@dataclass
class Config:
    # --- HubSpot ---
    hubspot_token: str
    personal_access_key: str | None = None
    hubspot_base_url: str = "https://api.hubapi.com"

    # Rate limiting. Defaults are for a Professional private app (190 req / 10s).
    # Set these to your portal's actual limits; the client keeps a safety margin.
    requests_per_10s: int = 190
    rate_limit_safety: float = 0.85          # use 85% of the allowance
    search_requests_per_sec: int = 5         # CRM search API has its own limit
    daily_limit: int = 625_000               # Professional; Free/Starter 250,000; Enterprise 1,000,000
    daily_reserve: int = 20_000              # stop when this few calls remain in the day
    max_concurrency: int = 0                 # 0 = derive from requests_per_10s
    max_retries: int = 8
    request_timeout: float = 120.0

    # --- Storage ---
    storage: str = "s3"                      # "s3" or "local" (local is for testing)
    s3_bucket: str | None = None
    s3_prefix: str = "hubspot"               # <S3_URI prefix>/<S3_FOLDER>; runs go under <s3_prefix>/<RUN_ID>/
    s3_endpoint_url: str | None = None       # set for MinIO / non-AWS S3-compatible stores
    s3_region: str | None = None
    s3_storage_class: str | None = None      # e.g. STANDARD_IA
    s3_sse: str | None = None                # e.g. AES256 or aws:kms
    s3_kms_key_id: str | None = None
    local_output_dir: str = "./export-output"

    # --- Run ---
    run_id: str = ""
    step_concurrency: int = 4                # how many export steps run at the same time
    file_download_concurrency: int = 8       # parallel file downloads from HubSpot CDN
    records_per_part: int = 5_000            # records per .jsonl.gz part file
    export_archived: bool = True
    export_property_history: bool = False   # big + slow; turn on if you need it
    cms_source_environments: list[str] = field(default_factory=lambda: ["published", "draft"])
    events_occurred_after: str | None = None  # ISO timestamp lower bound for events export
    cms_source_root_folders: list[str] = field(default_factory=list)  # seed folders if root listing fails
    files_start_year: int = 2006             # earliest year scanned for File Manager files
    history_start_year: int = 2006           # earliest year for email statistics and web analytics
    # One API call per contact: subscription status (when the batch API isn't on the plan)
    # and sequence enrollments. Turn off for very large portals if the daily limit is tight.
    export_per_contact: bool = True
    log_dir: str = "./logs"
    log_level: str = "INFO"
    log_upload_interval_sec: int = 300
    host: str = field(default_factory=socket.gethostname)

    @property
    def derived_concurrency(self) -> int:
        if self.max_concurrency > 0:
            return self.max_concurrency
        # ~ requests per second allowed, times ~1s average latency, a little headroom.
        per_sec = self.requests_per_10s * self.rate_limit_safety / 10
        return max(4, min(64, int(per_sec * 1.5)))

    @classmethod
    def from_env(cls) -> "Config":
        storage = (_env("STORAGE", "s3") or "s3").lower()
        token = _env("HUBSPOT_API_KEY") or ""
        pak = _env("HUBSPOT_PERSONAL_ACCESS_KEY")
        if not token and not pak:
            renamed = [n for n in ("API_KEY", "HUBSPOT_ACCESS_TOKEN") if _env(n)]
            hint = f" ({' and '.join(renamed)} was renamed to HUBSPOT_API_KEY)" if renamed else ""
            raise SystemExit("Missing HubSpot credential: set HUBSPOT_API_KEY (Service Key token) or "
                             f"HUBSPOT_PERSONAL_ACCESS_KEY in .env{hint}")
        bucket, prefix = _env("S3_BUCKET"), _env("S3_PREFIX", "")
        s3_uri = _env("S3_URI")
        if s3_uri:
            bucket, prefix = parse_s3_uri(s3_uri)
        if storage == "s3" and not bucket:
            raise SystemExit("Missing S3 destination: set S3_URI=s3://bucket/optional/prefix in .env")
        cfg = cls(
            hubspot_token=token,
            personal_access_key=None if token else pak,
            hubspot_base_url=_env("HUBSPOT_BASE_URL", "https://api.hubapi.com"),  # type: ignore[arg-type]
            requests_per_10s=_int("HUBSPOT_REQUESTS_PER_10S", 190),
            rate_limit_safety=_float("HUBSPOT_RATE_LIMIT_SAFETY", 0.85),
            search_requests_per_sec=_int("HUBSPOT_SEARCH_REQUESTS_PER_SEC", 5),
            daily_limit=_int("HUBSPOT_DAILY_LIMIT", 625_000),
            daily_reserve=_int("HUBSPOT_DAILY_RESERVE", 20_000),
            max_concurrency=_int("HUBSPOT_MAX_CONCURRENCY", 0),
            max_retries=_int("HUBSPOT_MAX_RETRIES", 8),
            request_timeout=_float("HUBSPOT_REQUEST_TIMEOUT", 120.0),
            storage=storage,
            s3_bucket=bucket,
            s3_prefix=join_prefix(prefix, _env("S3_FOLDER", "hubspot")),
            s3_endpoint_url=_env("S3_ENDPOINT_URL"),
            s3_region=access_point_region(bucket) or _env("S3_REGION") or _env("AWS_REGION")
            or _env("AWS_DEFAULT_REGION"),
            s3_storage_class=_env("S3_STORAGE_CLASS"),
            s3_sse=_env("S3_SSE"),
            s3_kms_key_id=_env("S3_KMS_KEY_ID"),
            local_output_dir=_env("LOCAL_OUTPUT_DIR", "./export-output"),  # type: ignore[arg-type]
            run_id=_env("RUN_ID") or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            step_concurrency=_int("STEP_CONCURRENCY", 4),
            file_download_concurrency=_int("FILE_DOWNLOAD_CONCURRENCY", 8),
            records_per_part=_int("RECORDS_PER_PART", 5_000),
            export_archived=_bool("EXPORT_ARCHIVED", True),
            export_property_history=_bool("EXPORT_PROPERTY_HISTORY", False),
            cms_source_environments=_list("CMS_SOURCE_ENVIRONMENTS") or ["published", "draft"],
            events_occurred_after=_env("EVENTS_OCCURRED_AFTER"),
            cms_source_root_folders=_list("CMS_SOURCE_ROOT_FOLDERS"),
            files_start_year=_int("FILES_START_YEAR", 2006),
            history_start_year=_int("HISTORY_START_YEAR", 2006),
            export_per_contact=_bool("EXPORT_PER_CONTACT", True),
            log_dir=_env("LOG_DIR", "./logs"),  # type: ignore[arg-type]
            log_level=(_env("LOG_LEVEL", "INFO") or "INFO").upper(),
            log_upload_interval_sec=_int("LOG_UPLOAD_INTERVAL_SEC", 300),
        )
        return cfg

    def redacted(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()}
        d["hubspot_token"] = "***redacted***" if self.hubspot_token else None
        d["personal_access_key"] = "***redacted***" if self.personal_access_key else None
        return d
