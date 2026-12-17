#!/usr/bin/env bash
# Build the activity page's image in Cloud Build, and name it for Terraform.
#
#   scripts/release/web_image.sh
#
# Needs: infra/build.tf applied (the Cloud Build API, the build's service account and
# source bucket), jq, and gcloud signed in. No local Docker.
#
# It deploys nothing. It writes the image's digest to infra/web_image.auto.tfvars,
# which Git ignores, so the next `terraform plan` in infra/ puts exactly these bytes
# on the Cloud Run service (infra/web.tf). src/velib/web/README.md has the order.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

if (($# > 0)); then
  sed -n '3,4p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi

# The image is named after the commit it was built from, so it must match that commit.
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Commit or remove your changes first: the image is tagged with the Git commit." >&2
  exit 1
fi
tag="$(git rev-parse --short HEAD)"

output() {
  terraform -chdir=infra output -raw "$1"
}

project_id="$(output project_id)"
image="$(output image_repository)/web"
build_account="$(output build_service_account)"
build_source_bucket="$(output build_source_bucket)"

echo "==> Building and pushing the image in Cloud Build (tag ${tag})"
# Only the files docker/web.gcloudignore lets through are uploaded, to the bucket
# infra/build.tf keeps for them, and the build runs as the service account set up
# there. Started in the background, so its log can be followed and its result read.
build_id="$(gcloud builds submit \
  --project "$project_id" \
  --config docker/web.cloudbuild.yaml \
  --ignore-file docker/web.gcloudignore \
  --service-account "$build_account" \
  --gcs-source-staging-dir "gs://${build_source_bucket}/source" \
  --substitutions "_IMAGE=${image}:${tag}" \
  --async \
  --format 'value(id)' \
  .)"
echo "Cloud Build ${build_id}:"
gcloud builds log "$build_id" --project "$project_id" --stream
build="$(gcloud builds describe "$build_id" --project "$project_id" --format json)"
status="$(jq -r '.status' <<<"$build")"
if [[ "$status" != SUCCESS ]]; then
  echo "Cloud Build ${build_id} ended with ${status}; nothing was written." >&2
  exit 1
fi
# Deploy the exact bytes that were just pushed, not whatever the tag points to later.
digest="$(jq -r --arg name "${image}:${tag}" \
  '.results.images[]? | select(.name == $name) | .digest' <<<"$build")"
if [[ "$digest" != sha256:* ]]; then
  echo "Cloud Build ${build_id} didn't report the image's digest." >&2
  exit 1
fi

cat >infra/web_image.auto.tfvars <<TFVARS
# Written by scripts/release/web_image.sh from commit ${tag}. Don't edit, don't commit.
web_image = "${image}@${digest}"
TFVARS
echo "==> Wrote infra/web_image.auto.tfvars: ${image}@${digest}"
echo "Next: terraform -chdir=infra plan -out=web.tfplan, read it, then apply that plan."
