moved {
  from = aws_s3_bucket.bucket
  to   = aws_s3_bucket.this
}

moved {
  from = aws_s3_bucket_policy.bucket_policy
  to   = aws_s3_bucket_policy.anonymous_read[0]
}

locals {
  kms_key_id = var.create_kms_key ? aws_kms_key.this[0].arn : var.kms_key_id
}

resource "aws_kms_key" "this" {
  count = var.create_kms_key ? 1 : 0

  description             = "Encrypts objects in s3://${var.bucket_name}"
  enable_key_rotation     = true
  deletion_window_in_days = var.kms_key_deletion_window_days
  tags                    = var.tags
}

resource "aws_kms_alias" "this" {
  count = var.create_kms_key ? 1 : 0

  name          = "alias/${replace(var.bucket_name, ".", "-")}"
  target_key_id = aws_kms_key.this[0].key_id
}

resource "aws_s3_bucket" "this" {
  bucket        = var.bucket_name
  force_destroy = var.force_destroy
  tags          = var.tags
}

resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.id
  versioning_configuration {
    status = var.enable_versioning ? "Enabled" : "Suspended"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = var.allow_anonymous_read ? "AES256" : "aws:kms"
      kms_master_key_id = var.allow_anonymous_read ? null : local.kms_key_id
    }
    bucket_key_enabled = var.create_kms_key ? true : null
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  bucket = aws_s3_bucket.this.id

  block_public_acls       = true
  block_public_policy     = var.block_public_policy != null ? var.block_public_policy : (var.allow_anonymous_read ? false : true)
  ignore_public_acls      = true
  restrict_public_buckets = var.restrict_public_buckets != null ? var.restrict_public_buckets : (var.allow_anonymous_read ? false : true)
}

resource "aws_s3_bucket_lifecycle_configuration" "this" {
  bucket = aws_s3_bucket.this.id

  rule {
    id     = "noncurrent-version-expiration"
    status = "Enabled"

    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_expiration_days
    }
  }

  dynamic "rule" {
    for_each = var.expiration_days > 0 ? [1] : []
    content {
      id     = "object-expiration"
      status = "Enabled"

      expiration {
        days = var.expiration_days
      }
    }
  }

  dynamic "rule" {
    for_each = var.abort_incomplete_multipart_upload_days > 0 ? [1] : []
    content {
      id     = "abort-incomplete-multipart-upload"
      status = "Enabled"

      abort_incomplete_multipart_upload {
        days_after_initiation = var.abort_incomplete_multipart_upload_days
      }
    }
  }

  dynamic "rule" {
    for_each = var.transition_to_ia ? [1] : []
    content {
      id     = "transition-to-ia"
      status = "Enabled"

      transition {
        days          = var.transition_to_ia_days
        storage_class = "INTELLIGENT_TIERING"
      }
    }
  }
}

data "aws_iam_policy_document" "anonymous_read" {

  # Caller-supplied statements. On a SID collision the inline statements below
  # win, so these cannot weaken DenyInsecureTransport.
  source_policy_documents = var.additional_policy_documents

  # Reject any request that did not arrive over TLS. Additive and safe: it
  # denies only traffic that is already plaintext. Required by SOC 2 (Vanta
  # test `aws-storage-buckets-enforce-https`).
  #
  # Never apply this to a bucket served through an S3 *static website*
  # endpoint. Those endpoints are HTTP-only, so the deny takes the site
  # offline. This module never configures website hosting, so the case cannot
  # arise here.
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.this.arn,
      "${aws_s3_bucket.this.arn}/*"
    ]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  dynamic "statement" {
    for_each = var.allow_anonymous_read && length(var.allowed_source_ips) > 0 ? [1] : []
    content {
      sid     = "AllowAnonymousReadFromAllowedIps"
      effect  = "Allow"
      actions = ["s3:GetObject"]
      resources = [
        "${aws_s3_bucket.this.arn}/*"
      ]
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      condition {
        test     = "IpAddress"
        variable = "aws:SourceIp"
        values   = var.allowed_source_ips
      }
    }
  }

  dynamic "statement" {
    for_each = var.allow_anonymous_read && length(var.allowed_vpc_ids) > 0 ? [1] : []
    content {
      sid     = "AllowAnonymousReadFromAllowedVpcs"
      effect  = "Allow"
      actions = ["s3:GetObject"]
      resources = [
        "${aws_s3_bucket.this.arn}/*"
      ]
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      condition {
        test     = "StringEquals"
        variable = "aws:SourceVpc"
        values   = var.allowed_vpc_ids
      }
    }
  }

  dynamic "statement" {
    for_each = length(var.s3_vpc_endpoint_id) > 0 ? [1] : []
    content {
      sid     = "AllowAccessViaVPCE"
      effect  = "Allow"
      actions = ["s3:GetObject", "s3:ListBucket"]
      resources = [
        aws_s3_bucket.this.arn,
        "${aws_s3_bucket.this.arn}/*"
      ]
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      condition {
        test     = "StringEquals"
        variable = "aws:SourceVpce"
        values   = [var.s3_vpc_endpoint_id]
      }
    }
  }
}

resource "aws_s3_bucket_policy" "anonymous_read" {
  count  = 1
  bucket = aws_s3_bucket.this.id
  policy = data.aws_iam_policy_document.anonymous_read.json
}
