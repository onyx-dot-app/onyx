resource "onyx_llm_provider" "openai" {
  name          = "openai-prod"
  provider_type = "openai"
  # api_key is kept in Terraform state. To keep the key out of state, swap in
  # the write-only pair instead (needs Terraform 1.11 or later):
  #   api_key_wo         = var.openai_api_key
  #   api_key_wo_version = 1
  api_key = var.openai_api_key

  # The complete set of the provider's models: anything omitted here is
  # removed from the provider on apply. A model with is_enabled = false stays
  # on the provider, but model pickers do not show it.
  model_configurations = [
    { name = "gpt-6-sol" },
    {
      name         = "gpt-6-luna"
      display_name = "GPT-6 Luna (cheap tier)"
    },
    {
      name       = "gpt-6-astra"
      is_enabled = false
    },
  ]
}
