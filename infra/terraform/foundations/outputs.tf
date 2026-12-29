# The short names read from config/<environment>/app.env: the import blocks of
# infra/terraform/dev/imports.tf use them.

output "accounts" {
  value = local.accounts
}

output "secrets" {
  value = local.secrets
}
