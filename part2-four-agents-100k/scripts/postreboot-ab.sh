#!/bin/bash
# postreboot-ab.sh — 10.12.2026, после перезагрузки ноды 2: считает ли модель так же, как до перезагрузки, В ТЕХ ЖЕ условиях.
# Повод: lp сразу после перезагрузки (итоговый конфиг 6 слотов + cache-ram 0, перед ним смоук) совпал с эталоном
# acc-lp-m2 (08:01, 4 слота, cache-ram по умолчанию, свежий старт → lp) только 4/24 ответа, KL 0.002.
#   R: конфиг эталона (MTP 2 / 1207, PAR=4, CTX=1048576, без --cache-ram), свежий старт → lp → сравнение с acc-lp-m2.
#   F: итоговый юнит без drop-in, свежий старт → lp → сравнение с R, с прогоном после перезагрузки и с эталоном.
# Служба ВСЕГДА возвращается в итоговую конфигурацию (trap), даже при ошибке/сигнале. Запуск: setsid -f.
set -u
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
AB="python3 -I $Q/accbench.py --host 192.0.2.2 --port 8095 --model flashnext"
CMPF='итог:|Δlogprob|прибл. KL|развилки:'

busy() { curl -s -m 5 http://192.0.2.2:8095/slots | python3 -I -c "import sys,json; print(sum(1 for x in json.load(sys.stdin) if x.get('is_processing')))" 2>/dev/null || echo 99; }
wait_idle() {
  for i in $(seq 1 12); do b=$(busy); [ "$b" = 0 ] && return 0; echo "  [$(date +%T)] занято мест: $b — жду"; sleep 10; done
  return 1
}

final_restore() {
  echo "##### возврат в итоговую конфигурацию $(date +%T)"
  $SSHN2 'bash -s' <<'EOS'
export LC_ALL=C
sudo -n rm -f /run/systemd/system/qwen4.service.d/mtp.conf && sudo -n systemctl daemon-reload && sudo -n systemctl restart qwen4
ok=0; for i in $(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && { ok=1; break; }; sleep 2; done
[ $ok = 1 ] || { echo "  СЕРВЕР НЕ ПОДНЯЛСЯ"; journalctl -u qwen4 -n 15 --no-pager -o cat; exit 8; }
P=$(systemctl show -p MainPID --value qwen4); C=$(tr "\0" " " < /proc/$P/cmdline); miss=0
for f in "--parallel 6" "--ctx-size 1572864" "--cache-ram 0" "--spec-type draft-mtp" "mtp-official-1207-Q8_0.gguf" "--spec-draft-n-max 2" "--cache-type-k f16" "--cache-type-v f16" "--batch-size 2048" "--ubatch-size 2048" "--reasoning-budget 16384" "--lazy-mode on" "--port 8095" "--alias flashnext,qwen4"; do
  echo "$C" | grep -qF -- "$f" || { echo "  MISS $f"; miss=1; }
done
echo "  [$(date +%T)] pid $P, DropInPaths=[$(systemctl show -p DropInPaths --value qwen4)], VK /opt: $(tr "\0" "\n" < /proc/$P/environ | grep -c "^VK_DRIVER_FILES=/opt/mesa-26.3.2")"
[ $miss = 0 ] && echo "  итоговая идентичность: OK" || { echo "  ИТОГОВАЯ ИДЕНТИЧНОСТЬ НЕ СОВПАЛА"; exit 7; }
EOS
}

echo "##### postreboot-ab старт $(date -Is)"
wait_idle || { echo "  модель занята запросами 2 мин — опыт пропущен, службу не трогал"; exit 0; }

trap 'echo "!! аварийный возврат"; final_restore' EXIT
trap 'exit 130' INT TERM HUP

echo "##### R: конфиг эталона (4 слота, кэш RAM по умолчанию, MTP 2 / 1207), свежий старт $(date +%T)"
$SSHN2 "bash -s -- $NEW" <<'EOS' || exit 6
export LC_ALL=C; NEW=$1
sudo -n mkdir -p /run/systemd/system/qwen4.service.d
printf '[Service]\nEnvironment=MTP=2\nEnvironment=MTP_FILE=%s\nEnvironment=PAR=4\nEnvironment=CTX=1048576\nEnvironment=CACHE_RAM=\n' "$NEW" | sudo -n tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null
sudo -n systemctl daemon-reload && sudo -n systemctl restart qwen4
ok=0; for i in $(seq 1 150); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && { ok=1; break; }; sleep 2; done
[ $ok = 1 ] || { echo "  СЕРВЕР НЕ ПОДНЯЛСЯ"; journalctl -u qwen4 -n 15 --no-pager -o cat; exit 8; }
P=$(systemctl show -p MainPID --value qwen4); C=$(tr "\0" " " < /proc/$P/cmdline)
echo "  [$(date +%T)] рука R: pid $P"
echo "$C" | grep -qE -- "--parallel 4 .*--ctx-size 1048576 .*draft-mtp.*mtp-official-1207.*spec-draft-n-max 2" || { echo "  ИДЕНТИЧНОСТЬ R НЕ СОВПАЛА: $C"; exit 7; }
echo "$C" | grep -qF -- "--cache-ram" && { echo "  ИДЕНТИЧНОСТЬ R: лишний --cache-ram"; exit 7; }
echo "  идентичность R: OK (4 слота, без --cache-ram, MTP 2 / 1207)"
EOS
$AB --label lp-postreboot-ref4 --scen lp
echo "== R против эталона 08:01 (acc-lp-m2)"; $AB --compare $Q/acc-lp-m2.json $Q/acc-lp-postreboot-ref4.json | grep -E "$CMPF"

trap - EXIT
final_restore || { echo "!! возврат не удался — повтор"; final_restore || exit 9; }

echo "##### F: итоговая конфигурация, свежий старт, lp сразу $(date +%T)"
$AB --label lp-final6-fresh --scen lp
echo "== F против R (те же условия старта, другой конфиг)"; $AB --compare $Q/acc-lp-postreboot-ref4.json $Q/acc-lp-final6-fresh.json | grep -E "$CMPF"
echo "== F против прогона после перезагрузки (тот же конфиг, перед ним был смоук)"; $AB --compare $Q/acc-lp-postreboot-m2.json $Q/acc-lp-final6-fresh.json | grep -E "$CMPF"
echo "== F против эталона 08:01"; $AB --compare $Q/acc-lp-m2.json $Q/acc-lp-final6-fresh.json | grep -E "$CMPF"
$SSHN2 'echo "  [$(date +%T)] qwen4 $(systemctl is-active qwen4), pid $(systemctl show -p MainPID --value qwen4), DropInPaths=[$(systemctl show -p DropInPaths --value qwen4)], сбросов GPU: $(journalctl -k -b --no-pager | grep -ciE "MODE2 reset|GPU reset|ring .* timeout|MES failed"), GTT $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1073741824 )) GiB, RAM avail $(free -g | awk "/^Mem/{print \$7}") GiB"'
echo "##### DONE $(date -Is)"
