#!/usr/bin/env bash
# Рендер overlay с конкретными образами, файлы в репозитории не меняются.
# Использование: scripts/render_release.sh <overlay> <образ api> <образ frontend> > release.yaml
# Образ - с тегом (repo:tag) или digest (repo@sha256:...).
set -euo pipefail

K8S="$(cd "$(dirname "$0")/../deployment/kubernetes" && pwd)"
OVERLAY="${1:?overlay}"
API_IMAGE="${2:?образ api}"
FRONTEND_IMAGE="${3:?образ frontend}"

# имена образов после overlay (то, что стоит в поле image до тега)
names="$(kubectl kustomize "$K8S/overlays/$OVERLAY" | sed -n 's/^ *image: //p' | sed 's/[:@].*$//' | sort -u)"
api_name="$(grep -E '(^|/)(credit-scoring-)?api$' <<<"$names")"
frontend_name="$(grep -E '(^|/)(credit-scoring-)?frontend$' <<<"$names")"

image_entry() {
    local name="$1" image="$2"
    echo "  - name: $name"
    if [[ "$image" == *@sha256:* ]]; then
        echo "    newName: ${image%@*}"
        echo "    digest: ${image#*@}"
    else
        echo "    newName: ${image%:*}"
        echo "    newTag: ${image##*:}"
    fi
}

# kustomize принимает только относительные пути, поэтому обёртка лежит рядом с overlays
tmp="$(mktemp -d "$K8S/.release-XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
{
    echo "apiVersion: kustomize.config.k8s.io/v1beta1"
    echo "kind: Kustomization"
    echo "resources:"
    echo "  - ../overlays/$OVERLAY"
    echo "images:"
    image_entry "$api_name" "$API_IMAGE"
    image_entry "$frontend_name" "$FRONTEND_IMAGE"
} >"$tmp/kustomization.yaml"
kubectl kustomize "$tmp"
