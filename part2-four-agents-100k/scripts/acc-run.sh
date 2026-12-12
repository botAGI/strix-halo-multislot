#!/bin/bash
# acc-run.sh — проверка точности и кэша на ноде 2 после deep-run.sh. 2026-12-10
# Каждая рука = runtime drop-in /run/systemd/system/qwen4.service.d/mtp.conf (переживает только до ребута).
# После рестарта проверяется ИДЕНТИЧНОСТЬ (cmdline + VK_DRIVER_FILES процесса), а не только /health.
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"

until grep -q "##### DONE" $Q/deep-run-20261210.log; do sleep 20; done
echo "##### acc-run старт $(date -Is)"

# 1) скрипт запуска: параметры PAR/CTX/CACHE_RAM/IDLE (по умолчанию поведение прежнее)
$SSHN2 'bash -s' < $Q/patch-qwen4-vk.sh || { echo "ПРАВКА СКРИПТА НЕ ПРОШЛА — стоп"; exit 1; }

arm() {  # arm "ИМЯ" "ENV1=..." "ENV2=..." ; ожидание: строка-шаблон для cmdline
  local name=$1; local expect=$2; shift 2
  local body="[Service]"; for e in "$@"; do body="$body\nEnvironment=$e"; done
  $SSHN2 "printf '$body\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; for i in \$(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && break; sleep 2; done
    P=\$(systemctl show -p MainPID --value qwen4); C=\$(tr '\0' ' ' < /proc/\$P/cmdline); V=\$(tr '\0' '\n' < /proc/\$P/environ | grep ^VK_DRIVER_FILES= || echo VK_DRIVER_FILES=системный)
    echo \"  [\$(date +%T)] рука $name: pid \$P, \$V\"; echo \"  cmdline хвост: \${C##*--log-timestamps}\"
    echo \"\$C\" | grep -qE -- '$expect' && echo '  идентичность: OK' || { echo '  ИДЕНТИЧНОСТЬ НЕ СОВПАЛА'; exit 7; }"
}
gpu_check() { $SSHN2 'echo "  GTT: $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1073741824 )) GiB, RAM avail: $(free -g | awk "/^Mem/{print \$7}") GiB, сбросов GPU: $(journalctl -k -b --no-pager | grep -ciE "MODE2 reset|GPU reset|ring .* timeout|MES failed"), рестартов: $(systemctl show qwen4 -p NRestarts --value)"'; }

cd /tmp
echo "##### РУКА 1: MTP выкл, Mesa 26"
arm m0 'flashnext,qwen4' MTP=0 MTP_FILE= || exit 1
$AB --label lp-m0-a --scen lp; $AB --label lp-m0-b --scen lp
$AB --label niah-m0 --scen niah --depths 32,64,128,192
$AB --label niahpar-m0 --scen niahpar --nagents 4 --agent-k 120
gpu_check

echo "##### РУКА 2: MTP 2 (голова 1207), Mesa 26, кэш RAM по умолчанию"
arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW || exit 1
$AB --label lp-m2 --scen lp
$AB --label niah-m2 --scen niah --depths 32,64,128,192
$AB --label niahpar-m2 --scen niahpar --nagents 4 --agent-k 120
echo "== уровни рассуждений (Hermes шлёт medium?) =="
for e in off minimal low medium high xhigh; do
  printf '  reasoning_effort=%-8s ' $e
  curl -s -m 120 -o /tmp/re-$e.json -w '%{http_code} ' http://192.0.2.2:8095/v1/chat/completions -H 'Content-Type: application/json' \
    -d "{\"model\":\"flashnext\",\"messages\":[{\"role\":\"user\",\"content\":\"2+2=?\"}],\"max_tokens\":300,\"reasoning_effort\":\"$e\"}"
  python3 -I -c "import json,sys;d=json.load(open('/tmp/re-$e.json'));m=(d.get('choices') or [{}])[0].get('message',{});print('рассуждений симв:',len(m.get('reasoning_content') or ''),'| ответ:',(m.get('content') or '')[:40].replace(chr(10),' '),'|',str(d.get('error',''))[:160])"
done
$AB --label canary-m2-cr8 --scen canary --nconv 6 --conv-k 64 --rounds 3 --workers 4
$SSHN2 'journalctl -u qwen4 --since "-15min" --no-pager -o cat | grep -cE "removing oldest entry" | sed "s/^/  вытеснений из RAM-кэша за 15 мин: /"'
gpu_check

echo "##### РУКА 3: MTP 2, кэш промптов в RAM ВЫКЛЮЧЕН (--cache-ram 0), 4 слота: цена вытеснений"
arm m2cr0 'cache-ram 0' MTP=2 MTP_FILE=$NEW CACHE_RAM=0 || exit 1
$AB --label canary-m2-cr0 --scen canary --nconv 6 --conv-k 64 --rounds 3 --workers 4
gpu_check

echo "##### РУКА 3б: MTP 2, кэш RAM выключен, 6 слотов по 262144 (4 агента + 2 места под побочные запросы)"
arm m2cr0p6 'parallel 6 .*ctx-size 1572864 .*cache-ram 0' MTP=2 MTP_FILE=$NEW CACHE_RAM=0 PAR=6 CTX=1572864 || exit 1
gpu_check
$AB --label canary-m2-cr0-p6 --scen canary --nconv 6 --conv-k 64 --rounds 3 --workers 6
gpu_check

echo "##### РУКА 4: старый драйвер Mesa 25, MTP выкл (сравнение математики драйверов)"
arm mesa25 'flashnext,qwen4' MESA=25 MTP=0 MTP_FILE= || exit 1
$AB --label lp-mesa25 --scen lp

echo "##### возврат: MTP 2 (голова 1207), Mesa 26"
arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW || exit 1

echo "##### СРАВНЕНИЯ"
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-m0-b.json
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-m2.json
$AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-mesa25.json
echo "##### DONE $(date -Is)"
