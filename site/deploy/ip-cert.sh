#!/bin/bash
# Ubuntu. Explicit opt-in only. Read IP-TLS.md before test or issue.
set -euo pipefail
umask 077

die() { printf '%s\n' "$*" >&2; exit 1; }
usage() {
  printf '%s\n' \
    '本机检查    sudo bash deploy/ip-cert.sh check 公网IPv4' \
    '测试验证    sudo bash deploy/ip-cert.sh test 公网IPv4 联系邮箱' \
    '正式申请    sudo bash deploy/ip-cert.sh issue 公网IPv4 联系邮箱' \
    '重新部署    sudo bash deploy/ip-cert.sh sync 公网IPv4'
}
action=${1:-help}
case "$action" in
  help|-h|--help) usage; exit 0 ;;
  check|sync|deploy) [[ $# == 2 ]] || { usage; exit 2; } ;;
  issue|test) [[ $# == 3 && $3 =~ ^[^[:space:]@-][^[:space:]@]*@[^[:space:]@]+\.[^[:space:]@]+$ ]] || { usage; exit 2; } ;;
  *) usage; exit 2 ;;
esac

ip=$2
python3 - "$ip" <<'PY'
import ipaddress, sys
try:
    addr = ipaddress.IPv4Address(sys.argv[1])
    if (str(addr) != sys.argv[1] or not addr.is_global or addr.is_multicast
            or addr.is_reserved or addr.is_loopback or addr.is_link_local):
        raise ValueError()
except ValueError:
    sys.exit("请使用本机实际可控制的公网 IPv4。")
PY

[[ $EUID == 0 ]] || die '请使用 sudo 运行。'
script=$(realpath -- "$0")
root=$(dirname "$(dirname "$script")")
[[ $script =~ ^/[a-zA-Z0-9_./-]+/deploy/ip-cert\.sh$ ]] || die '请将完整项目放在 /opt/nebula 等无空格的英文路径。'
cd "$root"
# Certbot will execute this script as root on renewal.
secure_path() {
  local p=$1
  while :; do
    [[ ! -L $p && $(stat -c %u -- "$p") == 0 ]] || die "请确保此路径由 root 持有且未使用符号链接   $p"
    (( (8#$(stat -c %a -- "$p") & 0022) == 0 )) || die "请取消组和其他用户对此路径的写权限   $p"
    [[ $p != / ]] || break
    p=$(dirname -- "$p")
  done
}
secure_path "$script"
for item in compose.yaml compose.yml docker-compose.yml docker-compose.yaml .env tls; do
  if [[ -e $item || -L $item ]]; then secure_path "$root/$item"; fi
done
for bin in docker openssl flock; do command -v "$bin" >/dev/null || die "缺少命令   $bin"; done
docker compose config --services | grep -Fx edge >/dev/null || die '请先配置好 Compose 项目与 edge 服务。'
name="nebula-ip-$ip"
lineage="/etc/letsencrypt/live/$name"
tls=$root/tls

if [[ $action == check || $action == test || $action == issue ]]; then
  command -v certbot >/dev/null || die '请先安装 Certbot 5.4 或更高版本。'
  version=$(certbot --version 2>&1)
  [[ $version =~ certbot[[:space:]]+([0-9]+)\.([0-9]+) ]] || die '未能确认 Certbot 版本。'
  (( BASH_REMATCH[1] > 5 || (BASH_REMATCH[1] == 5 && BASH_REMATCH[2] >= 4) )) || die '需要 Certbot 5.4 或更高版本。'
  docker compose ps --quiet edge >/dev/null
  if command -v ss >/dev/null; then
    listeners=$(ss -H -ltn 'sport = :80')
    [[ -z $listeners ]] || die '本机 TCP 80 正在使用。请使用 webroot 方案或改用其他可用的专用服务器。'
  fi
  if [[ $action == check ]]; then
    echo "本机检查通过。外部 TCP 80 可达性仍需测试。$version"
    exit 0
  fi
  opts=(certonly --standalone --http-01-address 0.0.0.0 --preferred-challenges http
        --preferred-profile shortlived --ip-address "$ip" --cert-name "$name"
        --non-interactive --agree-tos --email "$3" --keep-until-expiring)
  if [[ $action == test ]]; then
    exec certbot "${opts[@]}" --dry-run --no-directory-hooks
  fi
  certbot "${opts[@]}" --server https://acme-v02.api.letsencrypt.org/directory \
    --deploy-hook "/bin/bash $script deploy $ip"
  # Certbot can return success even if a hook failed, or retain an existing certificate.
  if cmp -s "$lineage/fullchain.pem" "$tls/fullchain.pem" &&
     cmp -s "$lineage/privkey.pem" "$tls/privkey.pem"; then
    echo '证书文件已就绪。请检查自动续期计划。'
    exit 0
  fi
elif [[ $action == deploy ]]; then
  [[ ${RENEWED_LINEAGE:-} == "$lineage" ]] || die '拒绝部署未匹配的证书。'
fi

# Commit a previously verified pair under a lock. nginx mounts the whole directory.
install -d -m 0700 -- "$tls"
exec 9<"$tls"
flock -x 9
stage=$(mktemp -d "$tls/.new-XXXXXXXX")
rollback=0
files=(fullchain.pem privkey.pem)
cleanup() {
  if (( rollback )); then
    for leaf in "${files[@]}"; do
      if [[ -f $stage/old-$leaf ]]; then
        mv -fT -- "$stage/old-$leaf" "$tls/$leaf"
      else
        rm -f -- "$tls/$leaf"
      fi
    done
    echo '部署失败，已恢复原来的证书文件。' >&2
  fi
  rm -rf -- "$stage"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
for leaf in "${files[@]}"; do
  [[ ! -L $tls/$leaf ]] || die 'TLS 目录含符号链接，已停止部署。'
  if [[ -e $tls/$leaf ]]; then
    [[ -f $tls/$leaf ]] || die 'TLS 目标路径必须为普通文件。'
    install -m 0600 -- "$tls/$leaf" "$stage/old-$leaf"
  fi
  install -m 0600 -- "$lineage/$leaf" "$stage/$leaf"
done
# Check IP SAN, validity, public trust chain and private-key match.
openssl verify -purpose sslserver -verify_ip "$ip" -untrusted "$stage/fullchain.pem" "$stage/fullchain.pem"
openssl x509 -in "$stage/fullchain.pem" -checkend 3600 -noout
openssl x509 -in "$stage/fullchain.pem" -pubkey -noout > "$stage/pub"
openssl pkey -in "$stage/privkey.pem" -passin pass: -pubout > "$stage/keypub"
cmp -s "$stage/pub" "$stage/keypub" || die '私钥和证书不匹配。'

running=$(docker compose ps --status running --quiet edge)
rollback=1
for leaf in "${files[@]}"; do mv -fT -- "$stage/$leaf" "$tls/$leaf"; done
if [[ -n $running ]]; then
  docker compose exec -T edge nginx -t
  docker compose exec -T edge nginx -s reload
  echo '已通知 edge 重新加载证书。'
else
  echo '证书文件已就绪。edge 下次启动时会加载它们。'
fi
rollback=0
