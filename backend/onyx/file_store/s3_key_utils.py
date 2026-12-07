"""
S3 key sanitization utilities for ensuring AWS S3 compatibility.

This module provides utilities for sanitizing file names to be compatible with
AWS S3 object key naming guidelines while ensuring uniqueness when significant
sanitization occurs.

Reference: https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-keys.html
"""

import hashlib
import re
import urllib.parse
from re import Match

HASH_LENGTH = 64
HASH_SEPARATOR_LENGTH = 1
HASH_WITH_SEPARATOR_LENGTH = HASH_LENGTH + HASH_SEPARATOR_LENGTH


def _encode_special_char(match: Match[str]) -> str:
    """Helper function to URL encode special characters."""
    return urllib.parse.quote(match.group(0), safe="")


def sanitize_s3_key_name(file_name: str) -> str:
    """
    Sanitize file name to be S3-compatible according to AWS guidelines.

    This method:
    1. Replaces problematic characters with safe alternatives
    2. URL-encodes characters that might require special handling
    3. Ensures the result is safe for S3 object keys
    4. Adds uniqueness when significant sanitization occurs

    Args:
        file_name: The original file name to sanitize

    Returns:
        A sanitized file name that is S3-compatible

    Reference: https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-keys.html
    """
    if not file_name:
        return "unnamed_file"

    original_name = file_name

    avoid_chars = r'[\\{}^%`\[\]"<>#|~/]'

    sanitized = re.sub(avoid_chars, "_", file_name)
    special_chars = r"[&$@=;:+,?\s]"

    sanitized = re.sub(special_chars, _encode_special_char, sanitized)

    needs_unicode_encoding = False
    try:
        sanitized.encode("ascii")
    except UnicodeEncodeError:
        needs_unicode_encoding = True
        sanitized = urllib.parse.quote(
            sanitized,
            safe="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.()!*",
        )

    sanitized = re.sub(r"^\.+", "", sanitized)

    sanitized = sanitized.rstrip(".")

    sanitized = re.sub(r"[-_]{2,}", "-", sanitized)

    if not sanitized:
        sanitized = "sanitized_file"

    significant_changes = (
        len(re.findall(avoid_chars, original_name)) > 3
        or needs_unicode_encoding
        or len(sanitized) > len(original_name) * 2
        or len(re.findall(special_chars, original_name)) > 5
    )

    if significant_changes:
        name_hash = hashlib.sha256(original_name.encode("utf-8")).hexdigest()[:8]

        if "." in sanitized and len(sanitized.split(".")[-1]) <= 10:
            name_parts = sanitized.rsplit(".", 1)
            sanitized = f"{name_parts[0]}_{name_hash}.{name_parts[1]}"
        else:
            sanitized = f"{sanitized}_{name_hash}"

    return sanitized


def generate_s3_key(
    file_name: str, prefix: str, tenant_id: str, max_key_length: int = 1024
) -> str:
    """
    Generate a complete S3 key from file name with prefix and tenant ID.

    Args:
        file_name: The original file name
        prefix: S3 key prefix (e.g., 'onyx-files')
        tenant_id: Tenant identifier
        max_key_length: Maximum allowed S3 key length (default: 1024)

    Returns:
        A complete S3 key that fits within the length limit
    """
    prefix_clean = prefix.strip("/")
    tenant_clean = tenant_id.strip("/")

    sanitized_file_name = sanitize_s3_key_name(file_name)

    prefix_and_tenant_parts = [prefix_clean, tenant_clean]
    prefix_and_tenant = "/".join(prefix_and_tenant_parts) + "/"
    max_file_name_length = max_key_length - len(prefix_and_tenant)

    if len(sanitized_file_name) < max_file_name_length:
        return "/".join(prefix_and_tenant_parts + [sanitized_file_name])

    file_hash = hashlib.sha256(file_name.encode("utf-8")).hexdigest()

    readable_part_max_length = max(0, max_file_name_length - HASH_WITH_SEPARATOR_LENGTH)

    if readable_part_max_length > 0:
        readable_part = sanitized_file_name[:readable_part_max_length]
        truncated_name = f"{readable_part}_{file_hash}"
    else:
        truncated_name = file_hash

    return "/".join(prefix_and_tenant_parts + [truncated_name])
