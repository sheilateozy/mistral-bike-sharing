# Four more database logins, next to the collector's: one for the agent's own
# code, one for SQL that an LLM writes on a live night, one for SQL an LLM
# writes when a past night is replayed, and one for the hourly station agent's SQL.
#
#   agent        member of the role agent_rw:    reads everything, writes only schema "agent"
#   llm          member of the role llm_ro:      reads a fixed list of tables, writes nothing
#   llm_replay   member of the role llm_asof_ro: reads only the views of schema "asof",
#                which keep the rows known at the run's clock; writes nothing
#   llm_station  member of the role llm_asof_station_ro: reads only the asof views the
#                station agent's table maps describe (not the nightly plan views, which
#                show whether a run is live or a replay); writes nothing
#
# What each role may do is set in a database migration
# (migrations/versions/5d48d6a6f74e_*.py, 09e155908d2c_*.py and c71e4d9a2b58_*.py),
# because only the login that owns the tables can grant rights on them. A login's
# migration must have run before the login is created: a login is made as a member
# of its role, and the role must exist. On live, apply 09e155908d2c before the plan
# that adds llm_replay, and c71e4d9a2b58 before the plan that adds llm_station.
# In a brand-new environment that takes two applies: first
# everything but the logins (`terraform plan -out=FILE` with a `-target` for
# each other file's resources, or simply before this file is added), then the
# deploy, which runs the migrations, then the logins.
#
# Why passwords, when the collector uses its Google identity: one agent process
# needs both logins at once, and a program has only one Google identity. With
# passwords the same code runs on a laptop and in the cluster.
#
# The passwords are made by Terraform and kept in Secret Manager. They are
# "write-only": Terraform hands each one to Google and keeps no copy, so no
# password is in the state file, in a saved plan or in any output.
# https://developer.hashicorp.com/terraform/language/manage-sensitive-data/write-only

locals {
  # Login name => the one database role it is a member of.
  password_logins = {
    agent       = "agent_rw"
    llm         = "llm_ro"
    llm_replay  = "llm_asof_ro"
    llm_station = "llm_asof_station_ro"
    # The activity page (web.tf): reads the eight tables it shows, writes nothing.
    # Its role comes from migration affb63bd59f5, which must run first.
    web = "web_ro"
  }

  # Raise this number to replace every password: Terraform then makes new ones,
  # stores them as new secret versions and sets them on the logins.
  password_version = 1
}

# A fresh random password on every run. Nothing uses it unless password_version
# changed, and it is never saved.
ephemeral "random_password" "login" {
  for_each = local.password_logins

  length = 32
  # Letters and digits only, so the password needs no escaping inside a
  # database URL. 32 of them is about 190 bits.
  special = false
}

resource "google_secret_manager_secret" "login_password" {
  for_each = local.password_logins

  secret_id = "velib-db-${each.key}-password"

  # Kept in the same region as everything else.
  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  depends_on = [google_project_service.enabled]
}

resource "google_secret_manager_secret_version" "login_password" {
  for_each = local.password_logins

  secret                 = google_secret_manager_secret.login_password[each.key].id
  secret_data_wo         = ephemeral.random_password.login[each.key].result
  secret_data_wo_version = local.password_version
}

# Reads the stored password back, in memory only, so the login below gets the
# very value that is in Secret Manager.
ephemeral "google_secret_manager_secret_version" "login_password" {
  for_each = local.password_logins

  secret  = google_secret_manager_secret.login_password[each.key].id
  version = google_secret_manager_secret_version.login_password[each.key].version
}

resource "google_sql_user" "login" {
  for_each = local.password_logins

  name     = each.key
  instance = google_sql_database_instance.main.name

  password_wo = ephemeral.google_secret_manager_secret_version.login_password[each.key].secret_data
  # Follows the secret's own version number, so whenever Secret Manager gets a
  # new password, for any reason, the login gets the same one.
  password_wo_version = tonumber(google_secret_manager_secret_version.login_password[each.key].version)

  # Without this, Cloud SQL makes every new password login a member of
  # cloudsqlsuperuser, which may create roles and databases. Naming a role here
  # gives the login that role and nothing else.
  # https://cloud.google.com/sql/docs/postgres/create-manage-users
  database_roles = [each.value]

  # Google's API refuses to delete a PostgreSQL user that holds roles. On
  # `terraform destroy`, just forget this user: it goes away with the instance.
  deletion_policy = "ABANDON"
}
