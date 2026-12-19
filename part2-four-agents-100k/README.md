# Four agents, 100K tokens each, one mini-PC: uncensored Qwen4-35B-A3B at Q8 on Strix Halo

**English** · [Журнал замеров на русском](JOURNAL.ru.md)

**90 minutes, 619 agent turns, 736 tool calls, 0 errors.** One Beelink GTR9 Pro (Ryzen AI
MAX+ 395, Radeon 8060S, 128 GB of unified memory) serves **four autonomous agents at once,
each with 100–190K tokens of history**, on Q8_0 weights of the uncensored Qwen4-35B-A3B with
an f16 KV cache. All 121 context checks came back with the agent's own marker and none with
a neighbour's. Measured on 2026-12-10 with llama.cpp on Vulkan/RADV.

This is Part 2 of [strix-halo-multislot](../README.md). Part 1 measured many short requests
at once on the same machine. This part measures a few long ones.

The question was not peak throughput. The operator's priorities, in order: accuracy no worse
than before (Q8 weights, uncompressed cache), stability in production, four parallel agents,
and speed last.

All numbers are measurements of this testbed: one machine, and one run per point unless the
journal says otherwise. Figures quoted from other people's stands are marked as unverified in
the journal and are not ours.

## Headline numbers

| Scenario | Result |
|---|---|
| 4 agents × 100–120K tokens each, MTP 2 | first load, TTFT in launch order a0 / a1 / a2 / a3: 437 / 563 / 272 / 125 s; later turns: TTFT 3.7–4.7 s (median per agent); 12–14 tok/s per agent while all four write |
| 90-minute soak, 4 agents, history 40K → ~180K, final config | 619 turns, 224 side requests, 736 tool calls, **0 errors**; turn TTFT after minute 10: median 3.1 s without thinking, 4.0 s with `high`; 12.3–12.4 tok/s per agent; markers 121 own / 0 foreign; 0 GPU resets |
| One agent, depth ladder, MTP 2 | generation 55.2 tok/s at 24K, 48.8 at 101K, 49.4 at 176K, 43.7 at 221K; reading 1081 → 631 tok/s; next turn TTFT 0.26–0.45 s up to 176K |
| Short context, 1 / 2 / 3 / 4 streams, MTP 2 | 57–62 / 45–48 / 32–33 / 29.5 tok/s per stream (118 in total at 4) |
| Short context, 8 slots × 131,072, 8 streams | 164.6 tok/s in total, 20.6 per stream |
| Needles in a haystack, 33K–174K tokens | 24/24 found, 6/6 "no" for absent nodes, 0 invented, with and without MTP |
| 4 agents at once, own haystack of 94–119K each | 32/32 correct, 0 codes from another agent's context |
| GSM8K (150) and MMLU-Pro (140), no MTP vs MTP 2 | 148 vs 147 and 115 vs 114; McNemar p = 1.00 for both |
| Reboot | 39 s from the reboot command to a listening model; token-level output bit-identical to the morning reference (24/24) |
| Memory, 6 × 262,144 with MTP 2 | GTT 94 GiB, about 9.5 GiB per slot; 22–28 GiB of RAM free |

**Correction (2026-12-19):** We mislabeled first-load TTFTs sorted from shortest to longest as launch order. The measurements are unchanged. Source: `turns[0].ttft`; launch order: `t_rel - wall`.

## Final configuration

Q8_0 weights, KV f16, MTP 2 with the official Qwen head of 2026-12-07, **6 slots × 262,144**,
RAM prompt cache off, `-b/-ub 2048`, reasoning budget 16,384, PLE table in the page cache
(`--lazy-mode on`), Mesa 26.3.2.

```
llama-server --model Qwen4-35B-A3B-Uncensored-Q8_0.gguf --host 0.0.0.0 --port 8095 --alias flashnext,qwen4 \
  --n-gpu-layers 999 --fit off --parallel 6 --no-kv-unified --ctx-size 1572864 --cache-ram 0 \
  --lazy-mode on --override-tensor "^per_layer_token_embd\.weight$=CPU" \
  --flash-attn on --cache-type-k f16 --cache-type-v f16 --batch-size 2048 --ubatch-size 2048 \
  --reasoning-budget 16384 --jinja --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 --metrics --log-timestamps \
  --spec-type draft-mtp --model-draft mtp-official-1207-Q8_0.gguf --spec-draft-n-max 2
```

The launch script and the systemd unit are in `node2-config/`.

## Testbed

| | |
|---|---|
| Machine | Beelink GTR9 Pro, AMD Ryzen AI MAX+ 395, Radeon 8060S (gfx1151), 128 GB LPDDR5X unified memory |
| GPU memory | GTT 117 GiB (`ttm.pages_limit=30787240`), VRAM window 512 MiB |
| OS and kernel | Ubuntu 24.04.5, kernel 7.0.0-44-generic, `amd_iommu=off zswap.enabled=0 amdgpu.lockup_timeout=60000 panic=10` |
| Vulkan driver | Mesa 26.3.2 RADV built from source with libdrm 2.4.134. The packaged 26.3.1 and 26.2.8 carry an ACO miscompile (Mesa #16952) |
| llama.cpp | tag b13133 plus cherry-pick `9fb86cce2` (#33651, a RADV prefill regression); build `b13134-a32279c8b`, Vulkan backend |
| Model | `OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF`, Q8_0, 59,402,710,592 bytes, sha256 `5bfd1e957ebb901c1737ba6253f1fa1aa4bf1047355a06c4903d48028eb3580f` |
| MTP head | the official Qwen head of 2026-12-07, ggml-org build `mtp-official-1207-Q8_0.gguf`, sha256 `26cf4dec3de9cbca3ed3f5a72278b091f86ab90320d4eaffc2b1557b744f7eb2` |

The weights are the OpenUncensored re-release, not the original Qwen4 checkpoint. Every score
here belongs to these weights.

Driver correctness: `test-backend-ops`, Vulkan against CPU, gave 26,279 OK and 0 FAIL on both
Mesa 26.3.2 and Mesa 25.2.8.

## What is inside

- `JOURNAL.ru.md`: the working journal of the day, in Russian. Full tables for 17 result
  sections, 11 findings, the long run, the reboot check and the caveats.
- `node2-config/`: the launch script and the systemd unit of the node.
- `scripts/`: the harnesses and the series runners. `agentbench.py` measures speed,
  `accbench.py` accuracy, `soak.py` the long run, `ramp.py` the growing load. Python standard
  library only.
- `results/`: raw JSON of every run and the logs of every series.
- `verify_lp.py`: recomputes the token-level comparisons from the dumps.
- `REDACTION.md`: what was removed or replaced before publication.
- `redact.py`: the script that did it. Its private map of replaced strings is not published.

## Method in short

- TTFT here is the time to the first token and includes reading the whole prompt. Reading and
  generation speed come from the server's `timings`.
- Depth in the tables is the real number of prompt tokens reported by the server, not the
  number requested.
- Every arm of an A/B is a systemd drop-in and a service restart. After the restart the
  harness checks the identity of the new process by its `cmdline` and `environ`, not only by
  `/health`.
- Every claim about a difference is checked against the same configuration run twice.
- The long-context corpus is real internal documentation in Markdown, Russian and English,
  about 4.2 million characters. It is not published.

## Findings (short, scoped to this testbed)

1. **Keep the reasoning level and the tool list constant within a conversation.** The Qwen4
   template puts both at the very start of the prompt. Change either one and the prompt
   diverges from the cache at character 46–51: the whole history is read again (about a
   minute per 50K tokens) and another agent's slot is evicted. With the mistake the soak made
   15 turns in five minutes with a turn TTFT of 6.4 s median and 56 s p95; without it 65 turns
   with 3.0 s and 6.4 s.
2. **A truncated tool call poisons the conversation.** If the model hits `max_tokens` inside
   the arguments of a call and the client stores that call in the history, llama.cpp answers
   HTTP 500 to every later request of this conversation: 56 errors in a row in one soak run.
   Give agents a large `max_tokens` and never store a call that ended with
   `finish_reason=length`.
3. **`reasoning_effort` accepts only off, low, high and xhigh.** `minimal` and `medium` return
   HTTP 400, so a client that defaults to `medium` fails on every request.
4. **Executors do not need thinking.** On 30 typical terminal and DevOps steps, each run
   twice: 59/60 correct without thinking at a median of 2.5 s per step, 54/60 with `low` and
   54/60 with `high`.
5. **MTP speeds up writing and slows down reading.** Generation at depth is 36–58% faster and
   reading is 11% slower. In a loop of tool calls the two roughly cancel out. Task scores do
   not change.
6. **MTP changes answers word for word, but no more than batching does.** Mean approximate KL
   over the top-5 is 0.0039 for MTP on against off, and 0.0051 for one stream against four
   streams without MTP. The noise floor of the same configuration run twice is 0.00003.
7. **With the RAM prompt cache off and enough slots nobody is evicted.** At 6 slots every turn
   takes its context from its own slot in 2–3 s. The cross-conversation test found 0 leaks in
   all three configurations (18/18 own markers).
8. **KV q8_0 buys nothing here once MTP is on,** and V-only q8_0 turns off the fast prefill
   path: reading 174K tokens takes 368 s instead of 233 s.
9. **Total throughput is not what an agent sees.** At four agents of about 110K tokens each,
   one agent gets 10.5–14 tok/s, with pauses of 2.4–4.0 s while a neighbour reads a batch of
   2,048 tokens.
10. **Long thinking did not help.** Without a reasoning cap, the questions where the model
    thought for more than 8K tokens were answered wrong, 3 of 3. The cap of 16,384 stays.
11. **Bit-exact repeatability needs the same request history.** A fresh start gives 24/24
    identical answers, also after a reboot and on a second machine with another kernel. After
    five smoke requests the same configuration matches in 4/24.
12. **Watch the cached share of prompt tokens.** It was 97.0% over the 30-minute growing load.
    At the default log level the server does not report full re-reads, so this share is the
    working signal.

## Check it yourself

```
python3 verify_lp.py            # token-level comparisons of the journal, from results/
sha256sum -c SHA256SUMS
```

The first command prints, among others: `22/24 identical` with mean KL 0.00003 for the noise
floor, `18/24` for Mesa 26.3.2 against 25.2.8, and `24/24` for every fresh-start pair.

## Caveats

- One machine, and one run per point for most points. GSM8K and MMLU-Pro come with a paired
  test.
- The needles are synthetic: they test finding facts in a long context, not reasoning over it.
- `nextact` is our own set of 30 tasks with a strict regex check: "status first, then
  restart" counts as an error.
- The tokens of the six long-context prompts in the token-level dumps are replaced by
  pseudonyms, because the answers quote the private corpus. Comparisons between runs are
  reproducible, the answer text is not. See `REDACTION.md`.

## License

MIT, the same as the rest of this repository. If you reuse the numbers, a link back to this
repository or to agmind.ai is appreciated.
