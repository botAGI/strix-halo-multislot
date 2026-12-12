#!/bin/bash
# agent-run.sh — нагрузка «исполнителей» (терминал/DevOps, tool calls): нужны ли размышления и помогает ли MTP. 2026-12-10.
# После bench-run.sh. nextact = 30 задач «правильный следующий шаг»; tools/tooldeep = цикл 4 агентов с инструментами.
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"
AG="python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext"
F='^== прогрев|символов на токен'
running() { for p in /proc/[0-9]*; do case "$(tr '\0' ' ' 2>/dev/null < $p/cmdline)" in "/bin/bash $Q/$1"*) return 0;; esac; done; return 1; }
sleep 2; while running bench-run.sh; do sleep 30; done
echo "##### agent-run старт $(date -Is)"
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
echo "##### РУКА A: MTP 2"
if arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW; then
  $AB --label nextact-m2 --scen nextact --modes off,low,high --reps 2 --workers 4
  for t in off high; do
    $AG --label tools-m2-$t --scen tools --nmax 4 --tools-think $t 2>&1 | grep -vE "$F" | grep -E "^== |^  tools-a[0-9] |->"
    $AG --label tooldeep-m2-$t --scen tooldeep --nmax 4 --tools-think $t --deep-k 100 --stagger 30 2>&1 | grep -vE "$F" | grep -E "^== |^  tools-a[0-9] |->"
  done
fi
echo "##### РУКА B: MTP выкл"
if arm m0 'flashnext,qwen4' MTP=0 MTP_FILE=; then
  $AG --label tools-m0-off --scen tools --nmax 4 --tools-think off 2>&1 | grep -vE "$F" | grep -E "^== |^  tools-a[0-9] |->"
  $AG --label tooldeep-m0-off --scen tooldeep --nmax 4 --tools-think off --deep-k 100 --stagger 30 2>&1 | grep -vE "$F" | grep -E "^== |^  tools-a[0-9] |->"
fi
echo "##### возврат MTP 2"
arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW
echo "##### DONE $(date -Is)"
