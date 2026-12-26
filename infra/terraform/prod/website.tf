# The website (#291), on Firebase Hosting. Its files are in the
# repository linkcast-website. It is only in prod, so it is not in foundations.

resource "google_project_service" "website" {
  for_each = toset([
    "firebase.googleapis.com",
    "firebasehosting.googleapis.com",
  ])

  project            = var.PROJECT_ID
  service            = each.value
  disable_on_destroy = false
}

# Firebase cannot be removed from a project.
resource "google_firebase_project" "website" {
  provider = google-beta
  project  = var.PROJECT_ID

  depends_on = [google_project_service.website]
}

# The id is public: it is not the default one, which is the project id. The same
# id is in firebase.json of the repository linkcast-website.
resource "google_firebase_hosting_site" "website" {
  provider = google-beta
  project  = google_firebase_project.website.project
  site_id  = var.WEBSITE_SITE_ID
}

resource "google_firebase_hosting_custom_domain" "main" {
  provider      = google-beta
  project       = var.PROJECT_ID
  site_id       = google_firebase_hosting_site.website.site_id
  custom_domain = var.WEBSITE_DOMAIN

  wait_dns_verification = false
}

resource "google_firebase_hosting_custom_domain" "redirect" {
  for_each = toset(split(",", var.WEBSITE_REDIRECT_DOMAINS))

  provider        = google-beta
  project         = var.PROJECT_ID
  site_id         = google_firebase_hosting_site.website.site_id
  custom_domain   = each.value
  redirect_target = google_firebase_hosting_custom_domain.main.custom_domain

  wait_dns_verification = false
}

# The records to set where the domains are registered.
output "website_dns" {
  value = {
    for name, domain in merge(
      { (var.WEBSITE_DOMAIN) = google_firebase_hosting_custom_domain.main },
      google_firebase_hosting_custom_domain.redirect,
    ) : name => domain.required_dns_updates
  }
}
