#!/usr/bin/env bash
# Leave Manager Web App - Portainer Stack + UniFi DNS + Caddy Deployment Script

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-${SCRIPT_DIR}/.env.deploy}"

if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

STACK_NAME="${STACK_NAME:-leave-manager}"
CONTAINER_NAME="${CONTAINER_NAME:-leave-manager}"
IMAGE_NAME="${IMAGE_NAME:-leave-manager:latest}"
BIND_HOST="${BIND_HOST:-0.0.0.0}"
PORT="${PORT:-${APP_PORT:-8088}}"
DATA_VOLUME="${DATA_VOLUME:-leave-manager-data}"
TZ="${TZ:-Asia/Hong_Kong}"
DOMAIN_NAME="${DOMAIN_NAME:-leave-manager.local}"
HOST_IP="${HOST_IP:-127.0.0.1}"
PORTAINER_URL="${PORTAINER_URL:-https://127.0.0.1:9443}"
UNIFI_HOST="${UNIFI_HOST:-}"
CUSTOM_CA_CERT="${CUSTOM_CA_CERT:-}"

ACTION="deploy"
DO_BUILD=true
SKIP_DNS=false
SKIP_CADDY=false

usage() {
  cat <<EOF
用法：./deploy.sh [選項]

此腳本會建置 Docker Image，透過本機 Portainer API 建立／更新 '${STACK_NAME}' Stack，
並自動確保 UniFi 靜態 DNS (${DOMAIN_NAME} -> ${HOST_IP}) 與 Caddy 反向代理設定就緒。

選項：
  -p, --port <PORT>          主機映射埠號（預設：${PORT}）
  -b, --bind <HOST>          綁定主機 IP（預設：${BIND_HOST}）
  -i, --image <IMAGE>        Docker Image 名稱（預設：${IMAGE_NAME}）
  -s, --stack <NAME>         Portainer Stack 名稱（預設：${STACK_NAME}）
  -v, --volume <VOLUME>      Docker Named Volume 名稱（預設：${DATA_VOLUME}）
      --domain <DOMAIN>      本地域名（預設：${DOMAIN_NAME}）
      --no-build             略過 docker build，直接用現有 image 更新 Portainer Stack
      --skip-dns             略過 UniFi DNS 檢查／更新
      --skip-caddy           略過 Caddy 反向代理檢查
      --stop                 透過 Portainer 停止 Stack
      --start                透過 Portainer 啟動已停止的 Stack
      --remove               從 Portainer 移除 Stack（保留 Docker Volume 資料）
      --status               查看 Portainer Stack 與容器執行狀態
      --logs                 即時查看容器日誌
  -h, --help                 顯示此說明
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -p|--port) PORT="$2"; shift 2 ;;
    -b|--bind) BIND_HOST="$2"; shift 2 ;;
    -i|--image) IMAGE_NAME="$2"; shift 2 ;;
    -s|--stack) STACK_NAME="$2"; shift 2 ;;
    -v|--volume) DATA_VOLUME="$2"; shift 2 ;;
    --domain) DOMAIN_NAME="$2"; shift 2 ;;
    --no-build) DO_BUILD=false; shift ;;
    --skip-dns) SKIP_DNS=true; shift ;;
    --skip-caddy) SKIP_CADDY=true; shift ;;
    --stop) ACTION="stop"; shift ;;
    --start) ACTION="start"; shift ;;
    --remove) ACTION="remove"; shift ;;
    --status) ACTION="status"; shift ;;
    --logs) ACTION="logs"; shift ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "錯誤：未知的參數 '$1'（請執行 ./deploy.sh --help 查看說明）" >&2
      exit 1
      ;;
  esac
done

check_prereqs() {
  if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
    echo "錯誤：無法連線至 Docker daemon。" >&2
    exit 1
  fi
  if [[ -z "${PORTAINER_API_KEY:-}" ]]; then
    echo "錯誤：尚未設定 PORTAINER_API_KEY，請先在 ${ENV_FILE} 中填寫。" >&2
    exit 1
  fi
}

portainer_stack_ctl() {
  local op="$1"
  PORTAINER_URL="$PORTAINER_URL" \
  PORTAINER_API_KEY="$PORTAINER_API_KEY" \
  STACK_NAME="$STACK_NAME" \
  COMPOSE_PATH="${SCRIPT_DIR}/docker-compose.yml" \
  IMAGE_NAME="$IMAGE_NAME" \
  BIND_HOST="$BIND_HOST" \
  APP_PORT="$PORT" \
  DATA_VOLUME="$DATA_VOLUME" \
  TZ="$TZ" \
  BUILD_ID="${BUILD_ID:-}" \
  python3 - "$op" <<'PY'
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

op = sys.argv[1]
pt_url = os.environ["PORTAINER_URL"].rstrip("/")
pt_key = os.environ["PORTAINER_API_KEY"]
stack_name = os.environ["STACK_NAME"]
compose_path = Path(os.environ["COMPOSE_PATH"])

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


def api(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-API-Key": pt_key, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{pt_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as he:
        detail = he.read().decode("utf-8", "ignore")
        raise RuntimeError(f"Portainer API {method} {path} 失敗 (HTTP {he.code}): {detail}") from he


endpoints = api("GET", "/api/endpoints")
local_ep = next((e for e in endpoints if e.get("Type") == 1 or e.get("Name") == "local"), None)
if not local_ep:
    raise RuntimeError("在 Portainer 中找不到 local Docker 環境 (endpoint)")
ep_id = local_ep["Id"]

stacks = api("GET", "/api/stacks")
stack = next((s for s in stacks if s.get("Name") == stack_name and s.get("EndpointId") == ep_id), None)

if op == "status":
    if stack:
        st_label = "Active (執行中)" if stack.get("Status") == 1 else f"Inactive (狀態碼 {stack.get('Status')})"
        print(f"Portainer Stack: {stack['Name']} (ID={stack['Id']}, Endpoint={ep_id}, Status={st_label})")
    else:
        print(f"Portainer Stack '{stack_name}' 尚未建立。")
    sys.exit(0)

if op == "deploy":
    compose_content = compose_path.read_text(encoding="utf-8")
    env_vars = [
        {"name": "IMAGE_NAME", "value": os.environ["IMAGE_NAME"]},
        {"name": "BIND_HOST", "value": os.environ["BIND_HOST"]},
        {"name": "APP_PORT", "value": os.environ["APP_PORT"]},
        {"name": "DATA_VOLUME", "value": os.environ["DATA_VOLUME"]},
        {"name": "TZ", "value": os.environ["TZ"]},
        {"name": "BUILD_ID", "value": os.environ.get("BUILD_ID", "")},
    ]
    if stack:
        print(f"正在透過 Portainer API 更新現有 Stack '{stack_name}' (ID={stack['Id']}, Endpoint={ep_id}) ...")
        api(
            "PUT",
            f"/api/stacks/{stack['Id']}?endpointId={ep_id}",
            {
                "stackFileContent": compose_content,
                "env": env_vars,
                "prune": True,
                "pullImage": False,
            },
        )
        print(f"✓ Portainer Stack '{stack_name}' 更新完成")
    else:
        print(f"正在透過 Portainer API 建立新 Stack '{stack_name}' (Endpoint={ep_id}) ...")
        created = api(
            "POST",
            f"/api/stacks/create/standalone/string?endpointId={ep_id}",
            {
                "name": stack_name,
                "stackFileContent": compose_content,
                "env": env_vars,
            },
        )
        print(f"✓ Portainer Stack '{stack_name}' 建立完成 (ID={created.get('Id')})")
    sys.exit(0)

if not stack:
    print(f"Portainer 中找不到 Stack '{stack_name}'。")
    sys.exit(0)

if op == "stop":
    api("POST", f"/api/stacks/{stack['Id']}/stop?endpointId={ep_id}")
    print(f"✓ 已透過 Portainer 停止 Stack '{stack_name}'")
elif op == "start":
    api("POST", f"/api/stacks/{stack['Id']}/start?endpointId={ep_id}")
    print(f"✓ 已透過 Portainer 啟動 Stack '{stack_name}'")
elif op == "remove":
    api("DELETE", f"/api/stacks/{stack['Id']}?endpointId={ep_id}")
    print(f"✓ 已從 Portainer 移除 Stack '{stack_name}'（Volume 資料仍保留）")
PY
}

ensure_unifi_dns() {
  if [[ "$SKIP_DNS" == true ]]; then
    return 0
  fi
  if [[ -z "${UNIFI_HOST:-}" || -z "${UNIFI_API_KEY:-}" ]]; then
    echo "提示：未設定 UNIFI_HOST 或 UNIFI_API_KEY，略過自動同步 UniFi DNS。"
    return 0
  fi

  UNIFI_HOST="$UNIFI_HOST" \
  UNIFI_API_KEY="$UNIFI_API_KEY" \
  DOMAIN_NAME="$DOMAIN_NAME" \
  HOST_IP="$HOST_IP" \
  CUSTOM_CA_CERT="$CUSTOM_CA_CERT" \
  python3 - <<'PY'
import json
import os
import ssl
import urllib.request
from pathlib import Path

unifi_host = os.environ["UNIFI_HOST"].rstrip("/")
api_key = os.environ["UNIFI_API_KEY"]
domain = os.environ["DOMAIN_NAME"]
host_ip = os.environ["HOST_IP"]
custom_ca = os.environ.get("CUSTOM_CA_CERT", "").strip()

ctx = ssl.create_default_context()
if custom_ca and Path(custom_ca).exists():
    ctx.load_verify_locations(custom_ca)
else:
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE


def req(method: str, url: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-API-KEY": api_key, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=15, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8"))


base = f"{unifi_host}/proxy/network/v2/api/site/default/static-dns"
records = req("GET", base)
existing = next((x for x in records if x.get("key") == domain), None)

if existing:
    if existing.get("value") == host_ip and existing.get("enabled", True):
        print(f"✓ UniFi DNS 已就緒：{domain} -> {host_ip}")
    else:
        payload = dict(existing)
        payload.update({"value": host_ip, "record_type": "A", "enabled": True})
        req("PUT", f"{base}/{existing['_id']}", payload)
        print(f"✓ UniFi DNS 已更新：{domain} -> {host_ip}")
else:
    req(
        "POST",
        base,
        {
            "key": domain,
            "value": host_ip,
            "record_type": "A",
            "enabled": True,
            "ttl": 0,
            "port": 0,
            "priority": 0,
            "weight": 0,
        },
    )
    print(f"✓ UniFi DNS 已新增：{domain} -> {host_ip}")
PY
}

health_check() {
  local url="$1"
  local ca_opt=()
  if [[ -n "${CUSTOM_CA_CERT:-}" && -f "${CUSTOM_CA_CERT}" ]]; then
    ca_opt=(--cacert "${CUSTOM_CA_CERT}")
  fi
  local i
  for ((i = 1; i <= 25; i++)); do
    if curl -fsS --max-time 2 "${ca_opt[@]}" "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

check_prereqs

case "$ACTION" in
  logs)
    docker logs -f --tail 100 "${CONTAINER_NAME}"
    exit 0
    ;;
  status)
    portainer_stack_ctl status
    docker ps -a --filter "name=^/${CONTAINER_NAME}$" --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"
    exit 0
    ;;
  stop|start|remove)
    portainer_stack_ctl "$ACTION"
    exit 0
    ;;
esac

# 1. Build local Docker image
if [[ "$DO_BUILD" == true ]]; then
  echo "[1/5] 正在建置 Docker image：${IMAGE_NAME} ..."
  docker build -t "${IMAGE_NAME}" "${SCRIPT_DIR}"
else
  echo "[1/5] 略過建置，使用現有 Docker image：${IMAGE_NAME}"
  if ! docker image inspect "${IMAGE_NAME}" >/dev/null 2>&1; then
    echo "錯誤：找不到 Docker image '${IMAGE_NAME}'，請移除 --no-build。" >&2
    exit 1
  fi
fi

# 2. Ensure persistent Docker Named Volume exists
BUILD_ID="$(docker image inspect -f '{{.Id}}' "${IMAGE_NAME}" 2>/dev/null || true)"
echo "[2/5] 確認 Docker Named Volume：${DATA_VOLUME}"
if ! docker volume inspect "${DATA_VOLUME}" >/dev/null 2>&1; then
  docker volume create "${DATA_VOLUME}" >/dev/null
fi

# Clean up legacy standalone container (not managed by Portainer compose stack) if present
if docker ps -a --format '{{.Names}}' | grep -Fxq "${CONTAINER_NAME}"; then
  EXISTING_PROJECT="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project" }}' "${CONTAINER_NAME}" 2>/dev/null || true)"
  if [[ "$EXISTING_PROJECT" != "$STACK_NAME" ]]; then
    echo "偵測到舊版非 Stack 納管容器 '${CONTAINER_NAME}'，正在移除以交由 Portainer 接管（保留資料 Volume）..."
    docker rm -f "${CONTAINER_NAME}" >/dev/null
  fi
fi

# 3. Deploy / Update Portainer Stack
echo "[3/5] 部署至本機 Portainer Stack (${STACK_NAME}) ..."
portainer_stack_ctl deploy

# 4. Sync UniFi static DNS
echo "[4/5] 檢查／同步 UniFi OS 靜態 DNS ..."
ensure_unifi_dns

# 5. Check Caddy reverse proxy & Health
echo "[5/5] 驗證服務健康狀態與 Caddy 反向代理 ..."
if ! health_check "http://127.0.0.1:${PORT}/api/health"; then
  echo "❌ 錯誤：本機容器 http://127.0.0.1:${PORT}/api/health 未通過健康檢查：" >&2
  docker logs "${CONTAINER_NAME}" >&2 || true
  exit 1
fi

CADDY_READY=false
if [[ "$SKIP_CADDY" == false ]] && [[ -f /etc/caddy/Caddyfile ]]; then
  if grep -Fq "${DOMAIN_NAME}" /etc/caddy/Caddyfile; then
    CADDY_READY=true
  elif [[ -x "${SCRIPT_DIR}/setup-caddy.sh" ]] && sudo -n true >/dev/null 2>&1; then
    echo "尚未在 /etc/caddy/Caddyfile 設定 ${DOMAIN_NAME}，現在執行 setup-caddy.sh..."
    "${SCRIPT_DIR}/setup-caddy.sh" "${DOMAIN_NAME}" "${PORT}"
    CADDY_READY=true
  fi
fi

echo ""
echo "=================================================="
echo "✅ 部署完成！已交由本機 Portainer Stack 管理"
echo "--------------------------------------------------"
echo "Portainer Stack ：${STACK_NAME} (${PORTAINER_URL})"
echo "本機容器健康檢查：http://127.0.0.1:${PORT}/api/health (OK)"
echo "資料儲存 Volume ：${DATA_VOLUME} -> /app/data/leave_manager.db"
if [[ "$CADDY_READY" == true ]]; then
  if health_check "https://${DOMAIN_NAME}/api/health"; then
    echo "本地域名存取    ：https://${DOMAIN_NAME} (HTTPS OK)"
  else
    echo "本地域名存取    ：https://${DOMAIN_NAME} (請確認 DNS 快取已更新)"
  fi
else
  echo "⚠️ 首次啟用域名請在你的終端機執行一次（需輸入 sudo 密碼重載 Caddy）："
  echo "   sudo ${SCRIPT_DIR}/setup-caddy.sh"
fi
echo "=================================================="
