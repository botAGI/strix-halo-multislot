#!/bin/bash
# 2026-12-10: Qwen4-35B-A3B (OpenUncensored Q8_0) ВМЕСТО Flash-Next на ноде 2. Решение оператора: точность Q8_0, KV f16 без сжатия,
# 4 слота, вся нода под модель, порт и имя модели прежние (8095, alias flashnext) + второе имя qwen4.
#   llama.cpp: b13133 + cherry-pick 9fb86cce2 (#33651: на RADV без magic bias, иначе prefill на RDNA3.5 −7…−19%).
#   per_layer_token_embd (n-gram PLE, 20.3 GiB Q8_0) → CPU, читается лениво (--lazy-mode on), на GPU ~35 GiB.
#   KV: 10 attention-слоёв × 2 KV-головы × 256 × f16 ≈ 20 KiB/токен → 4 × 262144 ≈ 20 GiB.
#   -b/-ub 2048: чекпойнты гибрида ложатся по границам ubatch (для Flash-Next ub>2048 ломал частичный кэш, 26.10).
# Драйвер: MESA=26 → /opt/mesa-26.3.2 (собран из исходников, своя libdrm 2.4.134 по RUNPATH; LD_LIBRARY_PATH НЕ задавать —
#   иначе подхватится системная libdrm 2.4.125). MESA=25 → системная Mesa 25.2.8.
# MTP=N → спекуляция MTP-головой (draft n-max N). Откат на Flash-Next: systemctl disable --now qwen4; systemctl enable --now flashnext.
set -u
BIN="$HOME/build/llamacpp-b13133-rf/build/bin/llama-server"
DIR=/var/lib/agmind/models/qwen4-35b-a3b-ou
MESA=${MESA:-26}; MTP=${MTP:-0}
if [ "$MESA" = 26 ]; then
  export VK_DRIVER_FILES=/opt/mesa-26.3.2/share/vulkan/icd.d/radeon_icd.x86_64.json; unset LD_LIBRARY_PATH
else
  export LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu
fi
EXTRA=()
[ "$MTP" != 0 ] && EXTRA=(--spec-type draft-mtp --model-draft "${MTP_FILE:-$DIR/mtp-Qwen4-35B-A3B-Uncensored-Q8_0.gguf}" --spec-draft-n-max "$MTP")
# 2026-12-10: A/B-параметры (пусто = прежнее поведение): CACHE_RAM (МиБ, 0 = кэш промптов в RAM выключен),
# RB (бюджет размышлений, по умолчанию 16384, -1 = без лимита), KVK/KVV (тип кэша K/V, по умолчанию f16), LAZY=off (n-gram таблица 20 ГиБ резидентно в RAM), IDLE=0 (--no-cache-idle-slots), PAR (слотов, по умолчанию 4), CTX (всего токенов, по умолчанию 4x262144).
[ -n "${CACHE_RAM:-}" ] && EXTRA+=(--cache-ram "$CACHE_RAM")
[ "${IDLE:-1}" = 0 ] && EXTRA+=(--no-cache-idle-slots)
# 2026-12-10: --log-verbosity 1 — как во flashnext с 08.11 (оператор: без логов): только ошибки, ни строки на запрос.
# Grafana берёт цифры из /metrics (Prometheus), а не из журнала — мониторинг не затрагивается (проверено).
exec "$BIN" \
  --model "$DIR/Qwen4-35B-A3B-Uncensored-Q8_0.gguf" \
  --host 0.0.0.0 --port 8095 --alias flashnext,qwen4 \
  --n-gpu-layers 999 --fit off \
  --parallel ${PAR:-4} --no-kv-unified --ctx-size ${CTX:-1048576} \
  --lazy-mode ${LAZY:-on} \
  --override-tensor "^per_layer_token_embd\.weight$=CPU" \
  --flash-attn on --cache-type-k ${KVK:-f16} --cache-type-v ${KVV:-f16} \
  --batch-size ${UB:-2048} --ubatch-size ${UB:-2048} \
  --reasoning-budget ${RB:-16384} \
  --jinja --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 \
  --metrics --log-timestamps --log-verbosity 1 "${EXTRA[@]}"
