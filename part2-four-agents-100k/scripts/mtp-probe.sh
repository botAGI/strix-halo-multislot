#!/bin/bash
# mtp-probe.sh — повтор probe.py sudoingX (is_prime, greedy, 512 ток) + русский аналог; руки MTP=0/2/3 на ноде 2. 2026-12-10
export LC_ALL=C; U=http://192.0.2.2:8095
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
EN='Write a Python function is_prime(n), then say in one sentence how it works.'
RU='Напиши на Python функцию is_prime(n), затем одним предложением объясни, как она работает.'
RUP='Напиши подробную инструкцию по настройке резервного копирования PostgreSQL, 400 слов.'
req(){ python3 -I -c 'import json,sys;print(json.dumps({"messages":[{"role":"user","content":sys.argv[1]}],"max_tokens":int(sys.argv[2]),"temperature":0,"top_k":1,"stream":False}))' "$1" "$2" | curl -s --max-time 300 -H 'Content-Type: application/json' -d @- $U/v1/chat/completions; }
met(){ curl -s -m 5 $U/metrics | awk '/^llamacpp:spec_decode_num_draft_tokens_total /{d=$2} /^llamacpp:spec_decode_num_accepted_tokens_total /{a=$2} END{printf "%d %d", d+0, a+0}'; }
for ARM in ${ARMS:-0 2 3}; do
  $SSHN2 "sudo mkdir -p /run/systemd/system/qwen4.service.d && printf '[Service]\nEnvironment=MTP=$ARM\nEnvironment=MTP_FILE=${MTP_FILE:-}\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; for i in \$(seq 1 120); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && break; sleep 2; done"
  echo "===== MTP=$ARM ($(curl -s $U/props | python3 -I -c 'import sys,json;print(json.load(sys.stdin).get("build_info"))'))"
  for P in EN RU RUP; do
    eval "TXT=\$$P"; req "$TXT" 32 >/dev/null; req "$TXT" 512 >/dev/null
    read d0 a0 <<< "$(met)"; S=""
    for r in 1 2 3; do S="$S $(req "$TXT" 512 | python3 -I -c 'import sys,json;t=json.load(sys.stdin)["timings"];print("%.1f" % t["predicted_per_second"])')"; done
    read d1 a1 <<< "$(met)"
    ACC=$(python3 -I -c "d=$d1-$d0;a=$a1-$a0;print('%.0f%%' % (100*a/d) if d else '-')")
    MED=$(echo $S | tr ' ' '\n' | sort -n | sed -n 2p)
    printf '  %-4s прогоны:%-18s медиана %-6s ток/с, угадано %s\n' "$P" "$S" "$MED" "$ACC"
  done
done
$SSHN2 "sudo rm -f /run/systemd/system/qwen4.service.d/mtp.conf && sudo systemctl daemon-reload && sudo systemctl restart qwen4; for i in \$(seq 1 120); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && break; sleep 2; done; echo восстановлен MTP из юнита: \$(systemctl show qwen4 -p Environment --value | tr ' ' '\n' | grep MTP)"
