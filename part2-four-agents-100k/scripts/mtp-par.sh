#!/bin/bash
# mtp-par.sh — параллельность 1..4 (dconc, прогрев+замер) и префилл свежих 32K на руках MTP. 2026-12-10
export LC_ALL=C; U=http://192.0.2.2:8095; Q=/home/user/flashnext-qsa
SSHN2="ssh -o BatchMode=yes -o ConnectTimeout=5 -o UserKnownHostsFile=/etc/agmind/inet-known_hosts -o StrictHostKeyChecking=yes user@192.0.2.2"
NEW=/var/lib/agmind/models/qwen4-35b-a3b-ou/mtp-official-1207-Q8_0.gguf
pp32(){ python3 -I - "$1" <<'PY'
import sys, json, http.client, random, os, importlib.util
spec = importlib.util.spec_from_file_location('ab', os.path.expanduser('~/flashnext-qsa/agentbench.py')); ab = importlib.util.module_from_spec(spec); spec.loader.exec_module(ab)
S = ab.Srv('192.0.2.2', 8095, 'flashnext', 'effort'); S.calibrate()
out = []
for k in range(2):
    ctx = S.context(32 * 1024, 424242 + 1000 * int(sys.argv[1]) + k)
    m = [{"role": "user", "content": f"Документ {random.random()}\n\n{ctx}\n\nКратко: о чём это?"}]
    r = S.chat_stream(m, 32, 'off', tag='pp32')
    t = r.get('timings') or {}
    out.append("%.0f" % (t.get('prompt_per_second') or 0))
print(" ".join(out))
PY
}
i=0
for ARM in "0:" "2:$NEW" "3:$NEW"; do i=$((i+1)); N=${ARM%%:*}; F=${ARM#*:}
  $SSHN2 "sudo mkdir -p /run/systemd/system/qwen4.service.d && printf '[Service]\nEnvironment=MTP=$N\nEnvironment=MTP_FILE=$F\n' | sudo tee /run/systemd/system/qwen4.service.d/mtp.conf >/dev/null && sudo systemctl daemon-reload && sudo systemctl restart qwen4; for i in \$(seq 1 120); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && break; sleep 2; done"
  echo "===== MTP=$N ${F:+(новая голова 1207)}"
  cd /tmp && timeout 600 python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext --label par-warm-$N --scen dconc --nmax 4 >/dev/null 2>&1
  cd /tmp && timeout 600 python3 -I $Q/agentbench.py --host 192.0.2.2 --port 8095 --model flashnext --label par-mtp$N-1207 --scen dconc --nmax 4 2>&1 | grep -E "^\s+->" | sed 's/окно генерации [0-9.]* с, //'
  echo "  префилл свежих 32K, ток/с: $(pp32 $i)"
done
$SSHN2 "sudo rm -f /run/systemd/system/qwen4.service.d/mtp.conf && sudo systemctl daemon-reload && sudo systemctl restart qwen4; for i in \$(seq 1 120); do curl -sf -m 3 http://127.0.0.1:8095/health >/dev/null && break; sleep 2; done; echo восстановлен юнит: \$(systemctl show qwen4 -p Environment --value)"
