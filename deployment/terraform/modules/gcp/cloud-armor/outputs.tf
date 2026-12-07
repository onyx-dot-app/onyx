output "policy_name" {
  description = "Name of the policy. Put it in a BackendConfig securityPolicy.name or a GCPBackendPolicy securityPolicy."
  value       = google_compute_security_policy.this.name
}

output "policy_id" {
  description = "ID of the policy"
  value       = google_compute_security_policy.this.id
}

output "policy_self_link" {
  description = "Self link of the policy, for a backend service's security_policy"
  value       = google_compute_security_policy.this.self_link
}

output "preview" {
  description = "Whether the WAF and rate limit rules only log by default"
  value       = var.preview
}
