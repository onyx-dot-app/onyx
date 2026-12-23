"""Signs a license with a test key, as the control plane does."""

import base64
import json

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ee.onyx.server.license.models import LicensePayload


def generate_test_key_pair() -> tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]:
    """Generate a test RSA key pair."""
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,  # Use smaller key for faster tests
    )
    public_key = private_key.public_key()
    return private_key, public_key


def create_signed_license(
    private_key: rsa.RSAPrivateKey,
    payload: LicensePayload,
) -> str:
    """Create a signed license for testing."""
    payload_json = json.dumps(payload.model_dump(mode="json"), sort_keys=True)
    signature = private_key.sign(
        payload_json.encode(),
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.MAX_LENGTH,
        ),
        hashes.SHA256(),
    )

    license_data = {
        "payload": payload.model_dump(mode="json"),
        "signature": base64.b64encode(signature).decode(),
    }

    return base64.b64encode(json.dumps(license_data).encode()).decode()
