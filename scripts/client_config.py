"""Portable connection policy. Credentials stay in the host environment."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ClientError(RuntimeError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def as_dict(self):
        return {"code": self.code, "message": str(self), **self.details}


@dataclass(frozen=True)
class Connection:
    api_base: str
    auth_mode: str
    data_mode: str
    api_key: str = field(repr=False)
    account_origin: str = ""


def origin(value):
    url = urlsplit(value)
    return url.scheme.lower(), url.hostname, url.port or (443 if url.scheme == "https" else 80)


def validate_url(value):
    try:
        url = urlsplit(value)
        valid = (len(value) <= 2048 and url.scheme in {"http", "https"} and url.hostname and not url.username
                 and not url.password and not url.query and not url.fragment and "?" not in value and "#" not in value
                 and not any(c.isspace() or ord(c) < 32 for c in value) and not any(c in value for c in "\\<>()")
                 and url.port != 0)
    except ValueError:
        valid = False
    if not valid:
        raise ClientError("CONFIG_INVALID", "Use a valid HTTP(S) URL without credentials, whitespace, query or fragment.")
    local = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if url.scheme == "http" and not local:
        raise ClientError("HTTPS_REQUIRED", "Non-local endpoints must use HTTPS.")
    if url.hostname.endswith(".invalid"):
        raise ClientError("CONFIG_REQUIRED", "Replace the example host with your deployed service address.")
    return url, local


def trusted_account_url(value, api_base, account_origin="", key=""):
    """Display only explicitly trusted links; never navigate or forward secrets."""
    if not isinstance(value, str) or (key and key in value):
        return None
    try:
        url, _ = validate_url(value)
        allowed = {origin(api_base)}
        if account_origin:
            allowed.add(origin(account_origin))
        if url.scheme == "https" and origin(value) in allowed:
            return value
    except (ClientError, ValueError):
        pass
    return None


def resolve_connection(args, environ=None):
    """CLI > environment > explicit JSON. Missing keys are allowed in auto mode."""
    env = os.environ if environ is None else environ
    config_path = args.config or env.get("DEEPFIN_MARKET_CONFIG")
    bundled = Path(__file__).resolve().parents[1] / "config.public.json"
    if not config_path and bundled.is_file():
        config_path = bundled
    config = {}
    if config_path:
        try:
            config = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise ClientError("CONFIG_INVALID", "Cannot read the selected JSON configuration; check its path and JSON syntax.") from None
        if not isinstance(config, dict) or set(config) - {"api_base", "auth_mode", "data_mode", "account_origin"}:
            raise ClientError("CONFIG_INVALID", "Configuration accepts only api_base, auth_mode, data_mode and account_origin. Store credentials in the host environment.")
        if any(not isinstance(value, str) for value in config.values()):
            raise ClientError("CONFIG_INVALID", "Configuration values must be strings.")
    base = (args.api_base or env.get("DEEPFIN_MARKET_API_BASE") or config.get("api_base", "")).strip().rstrip("/")
    auth_mode = "none" if args.demo else args.auth_mode or env.get("DEEPFIN_MARKET_AUTH_MODE") or config.get("auth_mode", "auto")
    default_mode = "demo" if args.demo or base.endswith("/market-demo") else "live"
    data_mode = args.data_mode or env.get("DEEPFIN_MARKET_DATA_MODE") or (
        default_mode if config_path == bundled and default_mode == "demo" else config.get("data_mode", default_mode)
    )
    account = (getattr(args, "account_origin", None) or env.get("DEEPFIN_MARKET_ACCOUNT_ORIGIN") or config.get("account_origin", "")).strip().rstrip("/")
    if not base:
        raise ClientError("CONFIG_REQUIRED", "Set DEEPFIN_MARKET_API_BASE or select --config.")
    _, local = validate_url(base)
    if args.demo and not local:
        raise ClientError("CONFIG_INVALID", "--demo is reserved for loopback testing. Use --auth-mode auto for the public service.")
    if account:
        url, _ = validate_url(account)
        if url.scheme != "https" or url.path:
            raise ClientError("CONFIG_INVALID", "account_origin must be an HTTPS origin without a path.")
    if auth_mode not in {"auto", "api_key", "none"}:
        raise ClientError("CONFIG_INVALID", "auth_mode must be auto, api_key or none.")
    if data_mode not in {"live", "demo"} or (args.demo and data_mode != "demo"):
        raise ClientError("DATA_MODE_UNSUPPORTED", "Use live for imported data. --demo cannot read live data.")
    key = env.get("DEEPFIN_MARKET_API_KEY", "").strip() if auth_mode != "none" else ""
    if auth_mode == "api_key" and not key:
        raise ClientError("API_KEY_REQUIRED", "Set DEEPFIN_MARKET_API_KEY in the host environment with market:read permission.")
    if len(key) > 512 or any(ord(c) < 32 or ord(c) > 126 for c in key):
        raise ClientError("API_KEY_INVALID", "The API key must be at most 512 printable ASCII characters.")
    return Connection(base, auth_mode, data_mode, key, account)
