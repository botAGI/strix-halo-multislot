#!/bin/bash
# xhigh-run.sh — хватает ли бюджета размышлений 16384 на уровне xhigh (его использует оператор). 2026-12-10.
# Рука: MTP 2, бюджет без лимита (RB=-1) → распределение длины рассуждений; сколько задач перешагнули бы 16K и как они решены.
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"
running() { for p in /proc/[0-9]*; do case "$(tr '\0' ' ' 2>/dev/null < $p/cmdline)" in "/bin/bash $Q/$1"*) return 0;; esac; done; return 1; }
sleep 5; while running bench-run.sh || running rest-run.sh; do sleep 30; done
echo "##### xhigh-run старт $(date -Is)"
$SSHN2 'bash -s' < $Q/patch-qwen4-vk.sh || { echo "ПРАВКА СКРИПТА НЕ ПРОШЛА — стоп"; exit 1; }
arm() {
  local name=$1; local expect=$2; shift 2
  local body="[Service]"; for e in "$@"; do body="$body\nEnvironment=$e"; done
  $SSHN2 "printf '$body\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; ok=0; for i in \$(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && { ok=1; break; }; sleep 2; done
    [ \$ok = 1 ] || { echo '  СЕРВЕР НЕ ПОДНЯЛСЯ'; journalctl -u qwen4 -n 15 --no-pager -o cat | tail -n 15; exit 8; }
    P=\$(systemctl show -p MainPID --value qwen4); C=\$(tr '\0' ' ' < /proc/\$P/cmdline)
    echo \"  [\$(date +%T)] рука $name: pid \$P\"
    echo \"\$C\" | grep -qE -- '$expect' && echo '  идентичность: OK' || { echo '  ИДЕНТИЧНОСТЬ НЕ СОВПАЛА'; exit 7; }"
}
cd /tmp
echo "##### РУКА X: MTP 2, бюджет размышлений без лимита, уровень xhigh"
if arm xhigh-rbinf 'reasoning-budget -1 .*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW RB=-1; then
  $AB --label xhigh-rbinf --scen gsm8k,mmlupro --n 20 --per-cat 3 --workers 4 --bench-think xhigh --max-tokens 65536
fi
echo "##### возврат: MTP 2, бюджет 16384"
arm m2 'reasoning-budget 16384 .*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW
echo "##### DONE $(date -Is)"
