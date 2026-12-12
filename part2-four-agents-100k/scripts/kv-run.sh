#!/bin/bash
# kv-run.sh — кэш K/V в 8 битах (q8_0) против f16 на ноде 2: точность (lp/иголки) и скорость (глубина, 4 агента x 120K).
# Запускается после mem-run.sh. 2026-12-10. Корректность ядра: test-backend-ops FLASH_ATTN_EXT hsk=256 q8_0/q8_0 — 11 OK (Mesa 26.3.2).
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"
AG="python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext"
F='^== прогрев|символов на токен'

running() { for p in /proc/[0-9]*; do case "$(tr '\0' ' ' 2>/dev/null < $p/cmdline)" in "/bin/bash $Q/$1"*) return 0;; esac; done; return 1; }
sleep 5; while running bench-run.sh || running rest-run.sh || running xhigh-run.sh || running tune-run.sh; do sleep 30; done
echo "##### kv-run старт $(date -Is)"

arm() {
  local name=$1; local expect=$2; shift 2
  local body="[Service]"; for e in "$@"; do body="$body\nEnvironment=$e"; done
  $SSHN2 "printf '$body\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; ok=0; for i in \$(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && { ok=1; break; }; sleep 2; done
    [ \$ok = 1 ] || { echo '  СЕРВЕР НЕ ПОДНЯЛСЯ'; journalctl -u qwen4 -n 15 --no-pager -o cat | tail -n 15; exit 8; }
    P=\$(systemctl show -p MainPID --value qwen4); C=\$(tr '\0' ' ' < /proc/\$P/cmdline)
    echo \"  [\$(date +%T)] рука $name: pid \$P\"
    echo \"\$C\" | grep -qE -- '$expect' && echo '  идентичность: OK' || { echo '  ИДЕНТИЧНОСТЬ НЕ СОВПАЛА'; exit 7; }"
}
restore() { arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2.*' MTP=2 MTP_FILE=$NEW; }
mem() { printf '  [%s] ' "$1"; $SSHN2 'echo "GTT: $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1073741824 )) GiB, RAM avail: $(free -g | awk "/^Mem/{print \$7}") GiB, сбросов GPU: $(journalctl -k -b --no-pager | grep -ciE "MODE2 reset|GPU reset|ring .* timeout|MES failed")"'; }
cd /tmp

echo "##### РУКА 1: кэш K и V в q8_0, MTP выкл — точность"
if arm kv8m0 'cache-type-k q8_0 --cache-type-v q8_0' MTP=0 MTP_FILE= KVK=q8_0 KVV=q8_0; then
  mem "kv8 старт"
  $AB --label lp-kv8-m0 --scen lp
  $AB --label niah-kv8-m0 --scen niah --depths 32,64,128,192
  $AB --label niahpar-kv8-m0 --scen niahpar --nagents 4 --agent-k 120
  echo "== скорость kv8 без MTP =="
  $AG --label kv8-m0-depth --scen depth --depths 32,128,192 2>&1 | grep -vE "$F"
  $AG --label kv8-m0-deep --scen deep --nmax 4 --deep-k 120 --deep-turns 4 --stagger 20 2>&1 | grep -vE "$F"
  mem "kv8 после 4x120K"
else restore; fi

echo "##### РУКА 2: кэш q8_0 + MTP 2 — скорость"
if arm kv8m2 'cache-type-k q8_0 --cache-type-v q8_0 .*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW KVK=q8_0 KVV=q8_0; then
  $AG --label kv8-m2-warm --scen dconc --nmax 4 2>&1 | grep -vE "$F"
  $AG --label kv8-m2-depth --scen depth --depths 32,128,192 2>&1 | grep -vE "$F"
  $AG --label kv8-m2-deep --scen deep --nmax 4 --deep-k 120 --deep-turns 4 --stagger 20 2>&1 | grep -vE "$F"
  $AB --label niahpar-kv8-m2 --scen niahpar --nagents 4 --agent-k 120
  mem "kv8+MTP после 4x120K"
else restore; fi

echo "##### РУКА 3: только V в q8_0 (K остаётся f16), MTP выкл — точность"
if arm kvv8m0 'cache-type-k f16 --cache-type-v q8_0' MTP=0 MTP_FILE= KVK=f16 KVV=q8_0; then
  $AB --label lp-kvv8-m0 --scen lp
  $AB --label niah-kvv8-m0 --scen niah --depths 128,192
fi

echo "##### возврат: f16, MTP 2"
restore

echo "##### СРАВНЕНИЯ (база: f16 без MTP, прогон A; шум = A против B)"
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-m0-b.json
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-kv8-m0.json
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-kvv8-m0.json
echo "##### DONE $(date -Is)"
