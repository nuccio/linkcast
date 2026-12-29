# The names, for the import blocks of the roots.

output "public" {
  value = { for key, service in local.public_services : key => service.name }
}

output "internal" {
  value = merge(
    { for step in local.steps : step => "linkcast-step-${step}-${var.environment}" },
    { ui_api = "linkcast-ui-api-${var.environment}" },
  )
}

output "ui" {
  value = "linkcast-ui-${var.environment}"
}

output "workflow" {
  value = local.workflow_name
}
