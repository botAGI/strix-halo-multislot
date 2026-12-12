#!/bin/bash
# tune-run.sh — доводка после kv-run.sh (2026-12-10): очередь графики Vulkan (защита от #33302 + возможный прирост на RADV),
# MTP глубины 3 против 2 на длинном контексте и на 4 агентах. Все руки — f16 KV, 4 слота, Mesa 26.3.2.
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"
AG="python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext"
F='^== прогрев|символов на токен'

running() { for p in /proc/[0-9]*; do case "$(tr '\0' ' ' 2>/dev/null < $p/cmdline)" in "/bin/bash $Q/$1"*) return 0;; esac; done; return 1; }
sleep 5; while running bench-run.sh || running rest-run.sh || running xhigh-run.sh; do sleep 30; done
echo "##### tune-run старт $(date -Is)"

arm() {  # arm ИМЯ РЕГЕКСП_CMDLINE РЕГЕКСП_ENVIRON ENV...
  local name=$1; local expect=$2; local expenv=$3; shift 3
  local body="[Service]"; for e in "$@"; do body="$body\nEnvironment=$e"; done
  $SSHN2 "printf '$body\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; ok=0; for i in \$(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && { ok=1; break; }; sleep 2; done
    [ \$ok = 1 ] || { echo '  СЕРВЕР НЕ ПОДНЯЛСЯ'; journalctl -u qwen4 -n 15 --no-pager -o cat | tail -n 15; exit 8; }
    P=\$(systemctl show -p MainPID --value qwen4); C=\$(tr '\0' ' ' < /proc/\$P/cmdline); E=\$(tr '\0' ' ' < /proc/\$P/environ)
    echo \"  [\$(date +%T)] рука $name: pid \$P\"
    echo \"\$C\" | grep -qE -- '$expect' && echo \"\$E\" | grep -qE -- '$expenv' && echo '  идентичность: OK' || { echo '  ИДЕНТИЧНОСТЬ НЕ СОВПАЛА'; exit 7; }"
}
restore() { arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' 'VK_DRIVER_FILES=/opt/mesa' MTP=2 MTP_FILE=$NEW; }
cd /tmp

echo "##### РУКА G: GGML_VK_ALLOW_GRAPHICS_QUEUE=1, MTP 2"
if arm gq 'spec-draft-n-max 2' 'GGML_VK_ALLOW_GRAPHICS_QUEUE=1' MTP=2 MTP_FILE=$NEW GGML_VK_ALLOW_GRAPHICS_QUEUE=1; then
  $SSHN2 'journalctl -u qwen4 -n 400 --no-pager -o cat | grep -iE "ggml_vulkan: [0-9]|queue|matrix cores" | head -5'
  $AB --label lp-gq-m2 --scen lp
  $AG --label gq-m2 --scen dconc,depth --nmax 4 --depths 32,128 2>&1 | grep -vE "$F"
else restore; fi

echo "##### РУКА M3: MTP глубины 3 (голова 1207), без очереди графики"
if arm m3 'spec-draft-n-max 3' 'VK_DRIVER_FILES=/opt/mesa' MTP=3 MTP_FILE=$NEW; then
  $AB --label lp-m3 --scen lp
  $AG --label m3-depth --scen dconc,depth --nmax 4 --depths 32,128,192 2>&1 | grep -vE "$F"
  $AG --label m3-deep --scen deep --nmax 4 --deep-k 120 --deep-turns 4 --stagger 20 2>&1 | grep -vE "$F"
else restore; fi

echo "##### КОНТРОЛЬ: MTP 2 (как в deep-run), dconc + depth тем же сценарием"
restore && $AG --label m2-ctrl --scen dconc,depth --nmax 4 --depths 32,128 2>&1 | grep -vE "$F"

echo "##### СРАВНЕНИЯ lp (база: MTP 2 = acc-lp-m2)"
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-m2.json
$AB --compare $Q/acc-lp-m2.json $Q/acc-lp-gq-m2.json
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-m3.json
echo "##### DONE $(date -Is)"
