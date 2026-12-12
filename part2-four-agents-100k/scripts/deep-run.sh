#!/bin/bash
# deep-run.sh — длинные замеры: лестница глубины + 4 агента × 120K; руки MTP. 2026-12-10
export LC_ALL=C; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
for ARM in ${ARMS:-"0:" "2:$NEW"}; do N=${ARM%%:*}; F=${ARM#*:}
  $SSHN2 "sudo mkdir -p /run/systemd/system/qwen4.service.d && printf '[Service]\nEnvironment=MTP=$N\nEnvironment=MTP_FILE=$F\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; for i in \$(seq 1 120); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && break; sleep 2; done"
  L=deep-mtp$N
  echo "##### MTP=$N ${F:+(голова 1207)} $(date -Is)"
  cd /tmp && python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext --label $L-warm --scen dconc --nmax 4 >/dev/null 2>&1
  cd /tmp && python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext --label $L-depth --scen depth --depths 32,64,128,192,256 2>&1 | grep -vE "^== прогрев|символов на токен"
  $SSHN2 'echo "  GTT после лестницы: $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1073741824 )) GiB, сбросов GPU: $(journalctl -k -b --no-pager | grep -ciE "MODE2 reset|GPU reset|ring .* timeout|MES failed")"'
  cd /tmp && python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext --label $L-deep --scen deep --nmax 4 --deep-k 120 --deep-turns 4 --stagger 20 2>&1 | grep -vE "^== прогрев|символов на токен"
  $SSHN2 'echo "  GTT после 4×120K: $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1073741824 )) GiB, RAM avail: $(free -g | awk "/^Mem/{print \$7}") GiB, сбросов GPU: $(journalctl -k -b --no-pager | grep -ciE "MODE2 reset|GPU reset|ring .* timeout|MES failed"), рестартов службы: $(systemctl show qwen4 -p NRestarts --value)"'
done
echo "##### DONE $(date -Is)"
