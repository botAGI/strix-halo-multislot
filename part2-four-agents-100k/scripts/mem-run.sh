#!/bin/bash
# mem-run.sh — «куда деть свободную память» на ноде 2, после acc-run.sh. 2026-12-10
# Руки: 8 слотов (пропускная способность 1..8 потоков + память), n-gram таблица резидентно (LAZY=off),
# порция чтения 4096 и 1024 (скорость чтения длинного контекста против пауз у соседей).
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AG="python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext"

running() { for p in /proc/[0-9]*; do case "$(tr '\0' ' ' 2>/dev/null < $p/cmdline)" in "/bin/bash $Q/acc-run.sh"*) return 0;; esac; done; return 1; }
sleep 5; while running; do sleep 30; done
echo "##### mem-run старт $(date -Is)"; tail -n 3 $Q/acc-run-20261210.log

arm() {
  local name=$1; local expect=$2; shift 2
  local body="[Service]"; for e in "$@"; do body="$body\nEnvironment=$e"; done
  $SSHN2 "printf '$body\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; ok=0; for i in \$(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && { ok=1; break; }; sleep 2; done
    [ \$ok = 1 ] || { echo '  СЕРВЕР НЕ ПОДНЯЛСЯ'; journalctl -u qwen4 -n 15 --no-pager -o cat | tail -n 15; exit 8; }
    P=\$(systemctl show -p MainPID --value qwen4); C=\$(tr '\0' ' ' < /proc/\$P/cmdline)
    echo \"  [\$(date +%T)] рука $name: pid \$P\"
    echo \"\$C\" | grep -qE -- '$expect' && echo '  идентичность: OK' || { echo '  ИДЕНТИЧНОСТЬ НЕ СОВПАЛА'; exit 7; }"
}
restore() { arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW; }
mem() { printf '  [%s] ' "$1"; $SSHN2 'echo "GTT: $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1073741824 )) GiB, RAM avail: $(free -g | awk "/^Mem/{print \$7}") GiB, сбросов GPU: $(journalctl -k -b --no-pager | grep -ciE "MODE2 reset|GPU reset|ring .* timeout|MES failed")"'; }
F='^== прогрев|символов на токен'
cd /tmp

# 10.12 11:25: 6 слотов x 262144 с MTP дали GTT 94 ГиБ (≈9.5 ГиБ на слот 262K: KV + ключи индексатора QSA + KV MTP),
# 8 x 262144 ≈ 113 ГиБ — у самого края RAM/GTT, риск OOM-killer (а у qwen4 OOMScoreAdjust=-500 → убьёт sshd и прочее).
# Поэтому 8 слотов меряем при том же общем контексте, что сейчас (8 x 131072): цель — масштабирование пропускной способности.
echo "##### РУКА A: 8 слотов по 131072 (общий контекст как у 4x262144), MTP 2, кэш RAM выкл"
if arm p8 'parallel 8 .*ctx-size 1048576' MTP=2 MTP_FILE=$NEW CACHE_RAM=0 PAR=8 CTX=1048576; then
  mem "8 слотов, после старта"
  $AG --label mem-p8 --scen dconc --nmax 8 2>&1 | grep -vE "$F"
  mem "8 слотов, после 8 потоков"
else echo "  8 слотов не стартовали — откат"; restore; fi

echo "##### РУКА B: n-gram таблица резидентно в RAM (LAZY=off), 4 слота, MTP 2"
if arm lazyoff 'lazy-mode off' MTP=2 MTP_FILE=$NEW LAZY=off; then
  mem "LAZY=off, после старта"
  $AG --label mem-lazyoff --scen single,dconc --nmax 4 2>&1 | grep -vE "$F"
  mem "LAZY=off, после замеров"
else restore; fi

echo "##### РУКА C: порция чтения 4096 (-b/-ub), 4 слота, MTP 2"
if arm ub4096 'batch-size 4096 --ubatch-size 4096' MTP=2 MTP_FILE=$NEW UB=4096; then
  mem "ub4096"
  $AG --label mem-ub4096 --scen depth,stall --depths 32,128 --nmax 4 2>&1 | grep -vE "$F"
else restore; fi

echo "##### РУКА D: порция чтения 1024, 4 слота, MTP 2"
if arm ub1024 'batch-size 1024 --ubatch-size 1024' MTP=2 MTP_FILE=$NEW UB=1024; then
  $AG --label mem-ub1024 --scen depth,stall --depths 32,128 --nmax 4 2>&1 | grep -vE "$F"
else restore; fi

echo "##### КОНТРОЛЬ: порция 2048 (как сейчас), тот же сценарий"
restore && $AG --label mem-ub2048 --scen depth,stall --depths 32,128 --nmax 4 2>&1 | grep -vE "$F"
mem "итог"
echo "##### DONE $(date -Is)"
