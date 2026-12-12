# tflint settings, written by the coding skill. Turn a rule off for one finding only:
#   # tflint-ignore: <rule> # <why it's safe here>
config {
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

# On top of "recommended": every variable and output says what it's for, and names
# are snake_case. terraform_standard_module_structure is left off on purpose: it
# demands empty variables.tf and outputs.tf files in every folder.
rule "terraform_documented_variables" {
  enabled = true
}

rule "terraform_documented_outputs" {
  enabled = true
}

rule "terraform_naming_convention" {
  enabled = true
}

# Google Cloud rules, such as machine types and regions that don't exist.
plugin "google" {
  enabled = true
  version = "0.41.0"
  source  = "github.com/terraform-linters/tflint-ruleset-google"
}
