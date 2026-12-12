#!/bin/bash
# rest-run.sh — доделать то, что оборвалось при перезапуске сессии 10.12 ~08:50: из acc-run — рука 3б (6 слотов, кэш выкл,
# тест на путаницу) и рука 4 (Mesa 25, lp); затем вся серия mem-run.sh. Ждёт bench-run.sh.
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"
running() { for p in /proc/[0-9]*; do case "$(tr '\0' ' ' 2>/dev/null < $p/cmdline)" in "/bin/bash $Q/$1"*) return 0;; esac; done; return 1; }
sleep 5; while running bench-run.sh || running agent-run.sh; do sleep 30; done
echo "##### rest-run старт $(date -Is)"
arm() {
  local name=$1; local expect=$2; shift 2
  local body="[Service]"; for e in "$@"; do body="$body\nEnvironment=$e"; done
  $SSHN2 "printf '$body\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; ok=0; for i in \$(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && { ok=1; break; }; sleep 2; done
    [ \$ok = 1 ] || { echo '  СЕРВЕР НЕ ПОДНЯЛСЯ'; journalctl -u qwen4 -n 15 --no-pager -o cat | tail -n 15; exit 8; }
    P=\$(systemctl show -p MainPID --value qwen4); C=\$(tr '\0' ' ' < /proc/\$P/cmdline); V=\$(tr '\0' '\n' < /proc/\$P/environ | grep ^VK_DRIVER_FILES= || echo VK_DRIVER_FILES=системный)
    echo \"  [\$(date +%T)] рука $name: pid \$P, \$V\"
    echo \"\$C\" | grep -qE -- '$expect' && echo '  идентичность: OK' || { echo '  ИДЕНТИЧНОСТЬ НЕ СОВПАЛА'; exit 7; }"
}
restore() { arm m2 'draft-mtp.*mtp-official-1207.*spec-draft-n-max 2' MTP=2 MTP_FILE=$NEW; }
gpu_check() { $SSHN2 'echo "  GTT: $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1073741824 )) GiB, RAM avail: $(free -g | awk "/^Mem/{print \$7}") GiB, сбросов GPU: $(journalctl -k -b --no-pager | grep -ciE "MODE2 reset|GPU reset|ring .* timeout|MES failed"), рестартов: $(systemctl show qwen4 -p NRestarts --value)"'; }
cd /tmp
echo "##### РУКА 3б: MTP 2, кэш RAM выключен, 6 слотов по 262144 (4 агента + 2 места под побочные запросы)"
if arm m2cr0p6 'parallel 6 .*ctx-size 1572864 .*cache-ram 0' MTP=2 MTP_FILE=$NEW CACHE_RAM=0 PAR=6 CTX=1572864; then
  gpu_check
  $AB --label canary-m2-cr0-p6 --scen canary --nconv 6 --conv-k 64 --rounds 3 --workers 6
  gpu_check
else restore; fi
echo "##### РУКА 4: старый драйвер Mesa 25, MTP выкл (сравнение математики драйверов)"
if arm mesa25 'flashnext,qwen4' MESA=25 MTP=0 MTP_FILE=; then
  $AB --label lp-mesa25 --scen lp
  echo "--- шум (Mesa 26 дважды):"; $AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-m0-b.json | tail -4
  echo "--- Mesa 26 vs Mesa 25:"; $AB --compare $Q/acc-lp-m0-a.json $Q/acc-lp-mesa25.json | tail -4
fi
restore
echo "##### rest-run: часть acc закончена $(date -Is); запускаю mem-run"
bash $Q/mem-run.sh > $Q/mem-run-20261210.log 2>&1
echo "##### DONE $(date -Is)"
