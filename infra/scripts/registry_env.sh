#!/usr/bin/env bash
# In ra (dạng KEY=VALUE cho $GITHUB_ENV) repo GHCR của image ứng dụng và tunnel.
#
# Mặc định lấy theo CHỦ repo hiện tại (GITHUB_REPOSITORY_OWNER, viết thường vì GHCR chỉ nhận
# chữ thường): token GITHUB_TOKEN của workflow chỉ đẩy được vào namespace của chủ repo. Hằng
# 'ghcr.io/ngtukien' ghi cứng trước đây gãy khi repo đổi chủ (Localhost218 → Nghaiz, 05/12/2026).
# Biến repo REGISTRY_IMAGE / TUNNEL_REGISTRY_IMAGE (truyền vào qua OVERRIDE_*) vẫn thắng nếu đặt.
set -euo pipefail

owner="${GITHUB_REPOSITORY_OWNER:?GITHUB_REPOSITORY_OWNER chưa đặt (chỉ chạy trong GitHub Actions)}"
app="${OVERRIDE_REGISTRY_IMAGE:-ghcr.io/${owner,,}/iot-cv}"
tunnel="${OVERRIDE_TUNNEL_IMAGE:-${app}-tunnel}"
sitl="${OVERRIDE_SITL_IMAGE:-${app}-sitl}"

pattern='^ghcr\.io/[a-z0-9._-]+/[a-z0-9._/-]+$'
for value in "$app" "$tunnel" "$sitl"; do
  [[ "$value" =~ $pattern ]] || { echo "Repo image không hợp lệ: $value" >&2; exit 1; }
done

echo "REGISTRY_IMAGE=${app}"
echo "TUNNEL_IMAGE=${tunnel}"
echo "TUNNEL_REGISTRY_IMAGE=${tunnel}"
echo "SITL_REGISTRY_IMAGE=${sitl}"
