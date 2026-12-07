
locals {
  lb_name = "${var.name}-l7"

  domain_keys = { for d in var.domains : d => "${local.lb_name}-${substr(sha1(d), 0, 8)}" }

  deletion_policy = var.deletion_protection ? "PREVENT" : "DELETE"
}

resource "google_compute_global_address" "this" {
  project      = var.project_id
  name         = local.lb_name
  description  = "L7 load balancer address for ${var.name}"
  address_type = "EXTERNAL"
  ip_version   = "IPV4"
  labels       = var.labels

  deletion_policy = local.deletion_policy
}

resource "google_certificate_manager_dns_authorization" "this" {
  for_each = local.domain_keys

  project     = var.project_id
  name        = each.value
  location    = "global"
  description = "DNS authorization for ${each.key}"
  domain      = each.key
  type        = "FIXED_RECORD"
  labels      = var.labels

  deletion_policy = local.deletion_policy
}

# One certificate per domain rather than one for all of them. A managed
# certificate cannot change its domains in place, and a replacement serves
# nothing until Google issues it, so a shared certificate would take every
# host offline each time the domain list changes.
resource "google_certificate_manager_certificate" "this" {
  for_each = local.domain_keys

  project     = var.project_id
  name        = each.value
  location    = "global"
  description = "Managed certificate for ${each.key}"
  scope       = "DEFAULT"
  labels      = var.labels

  managed {
    domains            = [each.key]
    dns_authorizations = [google_certificate_manager_dns_authorization.this[each.key].id]
  }
}

resource "google_certificate_manager_certificate_map" "this" {
  project     = var.project_id
  name        = local.lb_name
  description = "Certificate map for the ${var.name} Gateway"
  labels      = var.labels
}

resource "google_certificate_manager_certificate_map_entry" "this" {
  for_each = local.domain_keys

  project      = var.project_id
  name         = each.value
  description  = "Serves the certificate for ${each.key}"
  map          = google_certificate_manager_certificate_map.this.name
  hostname     = each.key
  certificates = [google_certificate_manager_certificate.this[each.key].id]
  labels       = var.labels
}
