// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

variable "doppler_write_token_k8s_at_home_min_ci" {
  sensitive = true
  type      = string
}

# tflint-ignore: terraform_unused_declarations
provider "doppler" {
  alias         = "k8s_at_home_min_ci"
  doppler_token = var.doppler_write_token_k8s_at_home_min_ci
}
