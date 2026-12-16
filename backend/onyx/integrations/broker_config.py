"""Installation identity for the self-hosted Google broker."""

import base64
import json
import os
import re
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import BaseModel, ConfigDict, SecretStr

from onyx.configs.app_configs import (
    ENCRYPTION_KEY_SECRET,
    ENCRYPTION_WRITE_KEY_ID,
    WEB_DOMAIN,
)
from onyx.integrations.broker_client import BrokerClient
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import is_ee_available
from shared_configs.configs import MULTI_TENANT

logger = setup_logger()


class Installation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    tenant_id: str
    origin: str
    private_key: SecretStr


def valid_site(tenant_id: str, origin: str) -> bool:
    return bool(
        tenant_id.strip()
        and re.fullmatch(
            r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", origin
        )
    )


def create_identity(path: Path, tenant_id: str, origin: str) -> dict[str, str]:
    """Store the private identity once and return only the enrollment fields."""
    if not valid_site(tenant_id, origin):
        raise ValueError("Use your tenant ID and a public HTTPS origin.")
    key = Ed25519PrivateKey.generate()
    site = {"tenant_id": tenant_id, "origin": origin}
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    ) as stream:
        json.dump(
            {**site, "private_key": base64.b64encode(key.private_bytes_raw()).decode()},
            stream,
        )
    return {
        **site,
        "public_key": base64.b64encode(key.public_key().public_bytes_raw()).decode(),
    }


def load_client(path: str, domain: str, multi_tenant: bool) -> BrokerClient | None:
    if not path or multi_tenant:
        return None
    try:
        site = Installation.model_validate_json(Path(path).read_bytes())
        if not valid_site(
            site.tenant_id, site.origin
        ) or site.origin != domain.removesuffix("/"):
            raise ValueError
        if not is_ee_available() or not (
            ENCRYPTION_KEY_SECRET or ENCRYPTION_WRITE_KEY_ID
        ):
            logger.error("Google broker disabled. Configure credential encryption.")
            return None
        key = Ed25519PrivateKey.from_private_bytes(
            base64.b64decode(site.private_key.get_secret_value(), validate=True)
        )
        return BrokerClient(tenant_id=site.tenant_id, origin=site.origin, key=key)
    except (OSError, ValueError):
        logger.error("Google broker disabled. Check installation file and WEB_DOMAIN.")
        return None


CLIENT = load_client(
    os.environ.get("ONYX_GOOGLE_BROKER_FILE", ""), WEB_DOMAIN, MULTI_TENANT
)

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Create a local Google broker identity."
    )
    parser.add_argument("tenant_id")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            create_identity(args.output, args.tenant_id, WEB_DOMAIN.removesuffix("/"))
        )
    )
