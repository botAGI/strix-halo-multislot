#!/bin/bash
# bench-run.sh — решающая проверка «MTP не делает хуже» на задачах с проверяемым ответом + контроль численного шума батча.
# После acc-run.sh и mem-run.sh. 2026-12-10.
# lppar: те же 24 задания, но по 4 одновременно (декод батчами, как у 4 агентов) — если расхождение с последовательным
# прогоном того же порядка, что у MTP, то отличие MTP — это класс «численный шум размера батча», а не поломка.
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"

running() { for p in /proc/[0-9]*; do case "$(tr '\0' ' ' < $p/cmdline 2>/dev/null)" in "/bin/bash $Q/$1"*) return 0;; esac; done; return 1; }
sleep 2; while running acc-run.sh || running mem-run.sh; do sleep 30; done
echo "##### bench-run старт $(date -Is)"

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
echo "##### РУКА 1: MTP выкл (4 слота, f16)"
arm m0 'flashnext,qwen4' MTP=0 MTP_FILE= || exit 1
$AB --label lppar-m0 --scen lppar --workers 4
$AB --label bench-m0 --scen gsm8k,mmlupro --n 150 --per-cat 10 --workers 4

echo "##### РУКА 2: MTP 2 (голова 1207)"
arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW || exit 1
$AB --label lppar-m2 --scen lppar --workers 4
$AB --label bench-m2 --scen gsm8k,mmlupro --n 150 --per-cat 10 --workers 4

echo "##### СРАВНЕНИЯ"
echo "--- контроль: последовательно vs 4 одновременно, оба без MTP (численный шум батча)"
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lppar-m0.json
echo "--- MTP vs без MTP, оба по 4 одновременно"
$AB --compare $Q/acc-lppar-m0.json $Q/acc-lppar-m2.json
echo "##### DONE $(date -Is)"
