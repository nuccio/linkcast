# The services and the workflow that the deploy scripts created, before Terraform
# (#350).
#
# The grants are not here: adding one that exists changes nothing, while
# importing a missing one stops the plan.
#
# After the import these blocks do nothing. A new project has nothing to import:
# remove this file before the first plan.

import {
  for_each = module.services.public

  to = module.services.google_cloud_run_v2_service.public[each.key]
  id = "projects/${var.PROJECT_ID}/locations/${var.REGION}/services/${each.value}"
}

import {
  for_each = module.services.internal

  to = module.services.google_cloud_run_v2_service.internal[each.key]
  id = "projects/${var.PROJECT_ID}/locations/${var.REGION}/services/${each.value}"
}

import {
  to = module.services.google_cloud_run_v2_service.ui
  id = "projects/${var.PROJECT_ID}/locations/${var.REGION}/services/${module.services.ui}"
}

import {
  to = module.services.google_workflows_workflow.episode
  id = "projects/${var.PROJECT_ID}/locations/${var.REGION}/workflows/${module.services.workflow}"
}
