#!/usr/bin/env python3
"""agentbench.py — замер llama-server под агентную нагрузку (2026-12-10).

Меряет то, что важно агентам: время до первого токена (TTFT), скорость генерации на поток,
суммарную скорость при 1..N параллельных потоках, подвисания потоков, пока другой читает длинный промпт,
и цикл «вызов инструмента -> ответ инструмента -> следующий ход» с проверкой валидности tool calls.
Только стандартная библиотека. Запуск: python3 -I agentbench.py --host H --port P --label L [--scen a,b,c]

Сценарии:
  single   — один поток: короткий промпт; свежие промпты 8K/32K/64K/128K (префилл, TTFT, декод на глубине);
             повторный ход в том же диалоге (TTFT с кэшем).
  conc     — 1..N параллельных агентов, у каждого свой контекст ~16K, ответ 400 токенов.
  stall    — N-1 агентов генерируют, затем приходит N-й со свежим промптом 64K: насколько подвисают остальные.
  tools    — N параллельных агентов, по 6 ходов с инструментами: валидность вызовов, TTFT хода, время задачи.
"""
import argparse, http.client, json, os, random, sys, threading, time

CORPUS_FILES = []
for root in (os.path.expanduser('~/AGmindx86/docs'), os.path.expanduser('~/.planning')):
    for dp, dn, fn in os.walk(root):
        for f in sorted(fn):
            if f.endswith('.md'):
                CORPUS_FILES.append(os.path.join(dp, f))
CORPUS = ''
for p in sorted(CORPUS_FILES):
    try:
        CORPUS += open(p, encoding='utf-8', errors='replace').read() + '\n\n'
    except Exception:
        pass
while len(CORPUS) < 3_000_000:
    CORPUS += CORPUS

TOOLS = [
    {"type": "function", "function": {"name": "run_shell", "description": "Выполнить shell-команду на сервере и вернуть stdout/stderr.",
     "parameters": {"type": "object", "properties": {"cmd": {"type": "string", "description": "команда"}, "timeout_s": {"type": "integer"}}, "required": ["cmd"]}}},
    {"type": "function", "function": {"name": "read_file", "description": "Прочитать файл целиком или диапазон строк.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "search_docs", "description": "Поиск по внутренней документации, возвращает фрагменты.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "top_k": {"type": "integer"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "write_file", "description": "Записать файл.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
]
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}

SYS = ("Ты автономный агент DevOps в приватной инфраструктуре. Отвечай по-русски. "
       "Решай задачу пошагово, вызывая инструменты; когда данных достаточно — дай итоговый ответ без вызовов.")


class Srv:
    def __init__(self, host, port, model, think_mode):
        self.host, self.port, self.model, self.think_mode = host, port, model, think_mode
        self.chars_per_tok = None
        self.lock = threading.Lock()

    def _conn(self, timeout=1800):
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def get_json(self, path):
        c = self._conn(30); c.request('GET', path); r = c.getresponse(); b = r.read(); c.close()
        return json.loads(b)

    def tokenize_len(self, text):
        c = self._conn(120)
        c.request('POST', '/tokenize', body=json.dumps({"content": text}), headers={"Content-Type": "application/json"})
        r = c.getresponse(); b = r.read(); c.close()
        return len(json.loads(b).get('tokens', []))

    def calibrate(self):
        sample = CORPUS[200_000:260_000]
        n = self.tokenize_len(sample)
        self.chars_per_tok = len(sample) / max(n, 1)
        return self.chars_per_tok

    def context(self, n_tokens, offset_seed):
        rnd = random.Random(offset_seed)
        n_chars = int(n_tokens * self.chars_per_tok)
        start = rnd.randrange(0, len(CORPUS) - n_chars - 1)
        return CORPUS[start:start + n_chars]

    def think_fields(self, think):
        # think: 'off' | 'low' | 'high'
        if think == 'off':
            if self.think_mode == 'kwargs':
                return {"chat_template_kwargs": {"enable_thinking": False}}
            return {"reasoning_effort": "off"}
        return {"reasoning_effort": think}

    def chat_stream(self, messages, max_tokens, think='off', tools=None, temperature=0.0, tag=''):
        payload = {"model": self.model, "messages": messages, "max_tokens": max_tokens, "stream": True,
                   "temperature": temperature, "timings_per_token": False}
        payload.update(self.think_fields(think))
        if tools:
            payload["tools"] = tools
        out = {"tag": tag, "ttft": None, "ttft_any": None, "gaps_max": 0.0, "n_events": 0, "content": "", "reasoning": "",
               "tool_calls": {}, "finish": None, "timings": None, "error": None}
        t0 = time.monotonic(); last = None
        try:
            c = self._conn()
            c.request('POST', '/v1/chat/completions', body=json.dumps(payload), headers={"Content-Type": "application/json"})
            r = c.getresponse()
            if r.status != 200:
                body = r.read()[:400]
                out["error"] = f"HTTP {r.status}: {body!r}"
                c.close()
                if r.status in (400, 500) and think == 'off' and self.think_mode == 'effort':
                    self.think_mode = 'kwargs'
                    return self.chat_stream(messages, max_tokens, think, tools, temperature, tag)
                return out
            buf = b''
            while True:
                chunk = r.read1(65536) if hasattr(r, 'read1') else r.read(4096)
                if not chunk:
                    break
                buf += chunk
                while b'\n' in buf:
                    line, buf = buf.split(b'\n', 1)
                    line = line.strip()
                    if not line.startswith(b'data:'):
                        continue
                    data = line[5:].strip()
                    if data == b'[DONE]':
                        continue
                    try:
                        ev = json.loads(data)
                    except Exception:
                        continue
                    now = time.monotonic()
                    if ev.get('timings'):
                        out['timings'] = ev['timings']
                    for ch in ev.get('choices', []):
                        d = ch.get('delta') or {}
                        got_any = False
                        if d.get('reasoning_content'):
                            out['reasoning'] += d['reasoning_content']; got_any = True
                        if d.get('content'):
                            out['content'] += d['content']; got_any = True
                            if out['ttft'] is None: out['ttft'] = now - t0
                        for tc in d.get('tool_calls') or []:
                            got_any = True
                            if out['ttft'] is None: out['ttft'] = now - t0
                            i = tc.get('index', 0)
                            slot = out['tool_calls'].setdefault(i, {"name": "", "arguments": "", "id": tc.get('id')})
                            f = tc.get('function') or {}
                            if f.get('name'): slot['name'] += f['name']
                            if f.get('arguments'): slot['arguments'] += f['arguments']
                        if got_any:
                            out['n_events'] += 1
                            if out['ttft_any'] is None: out['ttft_any'] = now - t0
                            if last is not None: out['gaps_max'] = max(out['gaps_max'], now - last)
                            last = now
                        if ch.get('finish_reason'):
                            out['finish'] = ch['finish_reason']
            c.close()
        except Exception as e:
            out['error'] = repr(e)
        out['wall'] = time.monotonic() - t0
        return out


def fmt_t(t):
    return '-' if t is None else ('%.2f' % t)


def summ(r):
    t = r.get('timings') or {}
    return {"tag": r['tag'], "ttft_any": r['ttft_any'], "ttft": r['ttft'], "wall": r.get('wall'),
            "prompt_n": t.get('prompt_n'), "cache_n": t.get('cache_n'), "prompt_tps": t.get('prompt_per_second'),
            "pred_n": t.get('predicted_n'), "pred_tps": t.get('predicted_per_second'), "gap_max": r['gaps_max'],
            "finish": r['finish'], "error": r['error'], "n_tool_calls": len(r['tool_calls'])}


def print_row(s):
    print("  %-26s ttft=%6s  prompt_n=%-7s cache_n=%-7s pp=%-7s pred_n=%-5s tg=%-6s wall=%-7s gap_max=%-5s %s%s" % (
        s['tag'][:26], fmt_t(s['ttft_any']), s['prompt_n'], s['cache_n'],
        '-' if s['prompt_tps'] is None else '%.0f' % s['prompt_tps'], s['pred_n'],
        '-' if s['pred_tps'] is None else '%.1f' % s['pred_tps'], fmt_t(s['wall']), '%.2f' % s['gap_max'],
        s['finish'] or '', (' ERR ' + s['error']) if s['error'] else ''), flush=True)


def scen_single(S, res):
    print("== single: короткий промпт ==", flush=True)
    m = [{"role": "system", "content": SYS}, {"role": "user", "content": "Напиши короткий рассказ (около 400 слов) о горной обсерватории."}]
    s = summ(S.chat_stream(m, 512, 'off', tag='short-512')); print_row(s); res.append(s)
    for k in (8, 32, 64, 128):
        print(f"== single: свежий промпт {k}K ==", flush=True)
        ctx = S.context(k * 1024, 1000 + k)
        m = [{"role": "system", "content": SYS},
             {"role": "user", "content": f"Документация ниже.\n\n{ctx}\n\nСформулируй три главных вывода из этой документации, кратко."}]
        s = summ(S.chat_stream(m, 256, 'off', tag=f'fresh-{k}K')); print_row(s); res.append(s)
        r1 = S.chat_stream(m, 256, 'off', tag=f'fresh-{k}K')
        m2 = m + [{"role": "assistant", "content": r1['content'] or 'ok'},
                  {"role": "user", "content": "Теперь одним предложением: какой вывод самый важный?"}]
        s = summ(S.chat_stream(m2, 64, 'off', tag=f'followup-{k}K')); print_row(s); res.append(s)


def run_parallel(S, jobs):
    out = [None] * len(jobs)
    bar = threading.Barrier(len(jobs))
    def worker(i, fn):
        bar.wait(); out[i] = fn()
    th = [threading.Thread(target=worker, args=(i, fn)) for i, fn in enumerate(jobs)]
    t0 = time.monotonic()
    for t in th: t.start()
    for t in th: t.join()
    return out, time.monotonic() - t0


def scen_conc(S, res, nmax):
    for n in range(1, nmax + 1):
        print(f"== conc: {n} параллельных агентов, контекст ~16K, ответ 400 токенов ==", flush=True)
        def mk(i):
            ctx = S.context(16 * 1024, 5000 + 97 * n + i)
            m = [{"role": "system", "content": SYS},
                 {"role": "user", "content": f"Агент {i}, сессия {random.random()}.\n\n{ctx}\n\nСоставь подробный план работ по этой документации, 10 пунктов."}]
            return lambda: S.chat_stream(m, 400, 'off', tag=f'conc{n}-a{i}')
        outs, wall = run_parallel(S, [mk(i) for i in range(n)])
        tot_tok = 0
        for o in outs:
            s = summ(o); print_row(s); res.append(s); tot_tok += (s['pred_n'] or 0)
        agg = tot_tok / wall if wall else 0
        print(f"  -> {n} потоков: всего {tot_tok} ток за {wall:.1f} с, суммарно {agg:.1f} ток/с", flush=True)
        res.append({"tag": f"conc{n}-aggregate", "agg_tps": agg, "wall": wall, "tokens": tot_tok})


def scen_dconc(S, res, nmax):
    """Чистая параллельная генерация: короткие промпты, N потоков одновременно, по 400 токенов."""
    for n in range(1, nmax + 1):
        print(f"== dconc: {n} потоков генерируют одновременно (короткий промпт, 400 токенов) ==", flush=True)
        def mk(i):
            m = [{"role": "system", "content": SYS},
                 {"role": "user", "content": f"Поток {i}, сессия {random.random()}. Напиши подробную инструкцию по настройке резервного копирования, 500 слов."}]
            return lambda: S.chat_stream(m, 400, 'off', tag=f'dconc{n}-s{i}')
        outs, wall = run_parallel(S, [mk(i) for i in range(n)])
        toks = 0; dec_span = 0.0
        for o in outs:
            s = summ(o); print_row(s); res.append(s); toks += (s['pred_n'] or 0)
            if s['wall'] and s['ttft_any']: dec_span = max(dec_span, s['wall'] - s['ttft_any'])
        agg = toks / dec_span if dec_span else 0
        print(f"  -> {n} потоков: {toks} ток, окно генерации {dec_span:.1f} с, суммарно {agg:.1f} ток/с, на поток {agg/n:.1f}", flush=True)
        res.append({"tag": f"dconc{n}-aggregate", "agg_tps": agg, "per_stream": agg / n, "dec_span": dec_span, "tokens": toks})


def scen_depth(S, res, depths):
    """Лестница глубины, один поток: свежий промпт глубины d -> TTFT (это весь префилл), скорость префилла,
    генерация 256 токенов на этой глубине; затем следующий ход в том же диалоге (кэш) -> TTFT."""
    for d in depths:
        print(f"== depth: свежий контекст {d}K, один поток ==", flush=True)
        ctx = S.context(d * 1024, 31337 + d)
        m = [{"role": "system", "content": SYS},
             {"role": "user", "content": f"Сессия {random.random()}. Ниже большой массив документации.\n\n{ctx}\n\nПеречисли пять главных тем этой документации, по одному абзацу на тему."}]
        r = S.chat_stream(m, 256, 'off', tag=f'depth-{d}K')
        s1 = summ(r); print_row(s1); res.append(s1)
        m2 = m + [{"role": "assistant", "content": r['content'] or 'ok'},
                  {"role": "user", "content": "Теперь в двух предложениях: какая из тем самая важная для эксплуатации и почему?"}]
        s2 = summ(S.chat_stream(m2, 128, 'off', tag=f'depth-{d}K-next')); print_row(s2); res.append(s2)


def scen_deep_agents(S, res, n, depth_k, turns, stagger):
    """n агентов, у каждого свой контекст ~depth_k, приходят с шагом stagger секунд; затем turns ходов:
    к диалогу добавляется вывод «инструмента» ~2K токенов, агент генерирует 300 токенов."""
    print(f"== deep: {n} агентов x ~{depth_k}K контекста, приход с шагом {stagger} с, {turns} ходов по ~2K новых токенов ==", flush=True)
    t_start = time.monotonic()
    def agent(i):
        def run():
            time.sleep(i * stagger)
            ctx = S.context(depth_k * 1024, 90000 + 1013 * i)
            msgs = [{"role": "system", "content": SYS},
                    {"role": "user", "content": f"[агент {i}, сессия {random.random()}] Изучи документацию ниже и будь готов отвечать по ней.\n\n{ctx}\n\nСначала кратко перечисли разделы."}]
            rec = {"tag": f"deep-a{i}", "turns": []}
            for k in range(turns + 1):
                r = S.chat_stream(msgs, 300, 'off', tag=f"deep-a{i}-t{k}")
                s = summ(r); s['t_rel'] = round(time.monotonic() - t_start, 1); rec["turns"].append(s); print_row(s)
                if r['error']: break
                msgs.append({"role": "assistant", "content": r['content'] or 'ok'})
                tool = S.context(2048, 70000 + 97 * i + 13 * k)
                msgs.append({"role": "user", "content": f"Результат инструмента (шаг {k+1}):\n{tool}\n\nОбнови вывод с учётом этого результата, кратко."})
            return rec
        return run
    outs, wall = run_parallel(S, [agent(i) for i in range(n)])
    for rec in outs:
        t = rec['turns']; first = t[0] if t else {}
        nxt = [x for x in t[1:] if x.get('ttft_any') is not None]
        tg = [x['pred_tps'] for x in t[1:] if x.get('pred_tps')]
        print("  %-8s первый ход: TTFT %s (prompt_n %s, pp %s) | след. ходы: TTFT медиана %s макс %s | генерация на глубине: %s ток/с | gap_max %.2f" % (
            rec['tag'], fmt_t(first.get('ttft_any')), first.get('prompt_n'), '-' if first.get('prompt_tps') is None else '%.0f' % first['prompt_tps'],
            fmt_t(sorted(x['ttft_any'] for x in nxt)[len(nxt)//2] if nxt else None), fmt_t(max(x['ttft_any'] for x in nxt) if nxt else None),
            ' '.join('%.1f' % v for v in tg), max((x['gap_max'] for x in t), default=0)), flush=True)
        res.append(rec)
    print(f"  -> {n} агентов закончили за {wall:.1f} с", flush=True)


def scen_stall(S, res, n):
    print(f"== stall: {n-1} агентов генерируют, потом приходит {n}-й со свежим промптом 64K ==", flush=True)
    def gen(i):
        m = [{"role": "system", "content": SYS}, {"role": "user", "content": f"Агент {i}. Напиши подробное руководство по резервному копированию, 600 слов."}]
        return lambda: S.chat_stream(m, 800, 'off', tag=f'stall-gen{i}')
    def late():
        time.sleep(4.0)
        ctx = S.context(64 * 1024, 7777)
        m = [{"role": "system", "content": SYS}, {"role": "user", "content": f"{ctx}\n\nКратко: о чём этот текст?"}]
        return S.chat_stream(m, 64, 'off', tag='stall-late64K')
    outs, wall = run_parallel(S, [gen(i) for i in range(n - 1)] + [late])
    for o in outs:
        s = summ(o); print_row(s); res.append(s)


def fake_tool_result(S, name, args, seed):
    body = S.context(1500, seed)
    return json.dumps({"ok": True, "tool": name, "args": args, "output": body}, ensure_ascii=False)


def scen_tools(S, res, n, turns=6, think='low', depth_k=0, stagger=0.0):
    print(f"== tools: {n} параллельных агентов, до {turns} ходов с инструментами, рассуждения={think}"
          + (f", история ~{depth_k}K токенов, старт с шагом {stagger:.0f} с" if depth_k else "") + " ==", flush=True)
    tasks = ["Проверь, почему сервис мониторинга не видит метрики второй ноды, и предложи исправление.",
             "Найди в документации, как устроен откат прод-скрипта модели, и опиши шаги.",
             "Выясни, какие флаги llama-server используются в проде и зачем каждый.",
             "Подготовь план обновления ядра на мастере с откатом, опираясь на документацию."]
    def agent(i):
        def run():
            time.sleep(i * stagger)
            msgs = [{"role": "system", "content": SYS}]
            if depth_k:
                # «история сессии»: большой кусок документации, как будто агент давно работает и уже всё прочитал
                msgs.append({"role": "user", "content": f"[агент {i}] Материалы сессии:\n\n{S.context(depth_k * 1024, 123000 + 71 * i)}\n\nПрочитай, ответь «готов»."})
                msgs.append({"role": "assistant", "content": "готов"})
            msgs.append({"role": "user", "content": f"[агент {i}] " + tasks[i % len(tasks)]})
            rec = {"tag": f"tools-a{i}", "turns": [], "valid": 0, "invalid": 0, "answered": False}
            t0 = time.monotonic()
            for k in range(turns):
                r = S.chat_stream(msgs, 1024, think, tools=TOOLS, temperature=0.6, tag=f"tools-a{i}-t{k}")
                s = summ(r); s['turn_wall'] = r.get('wall'); rec["turns"].append(s); print_row(s)
                if r['error']:
                    break
                if not r['tool_calls']:
                    rec["answered"] = bool(r['content'].strip()); break
                calls = []
                for idx in sorted(r['tool_calls']):
                    tc = r['tool_calls'][idx]
                    ok = tc['name'] in TOOL_NAMES
                    try:
                        a = json.loads(tc['arguments'] or '{}'); ok = ok and isinstance(a, dict)
                    except Exception:
                        a = {}; ok = False
                    rec["valid" if ok else "invalid"] += 1
                    calls.append((tc, a))
                msgs.append({"role": "assistant", "content": r['content'] or "",
                             "tool_calls": [{"id": tc.get('id') or f"call_{i}_{k}_{j}", "type": "function",
                                             "function": {"name": tc['name'], "arguments": tc['arguments'] or '{}'}}
                                            for j, (tc, a) in enumerate(calls)]})
                for j, (tc, a) in enumerate(calls):
                    msgs.append({"role": "tool", "tool_call_id": tc.get('id') or f"call_{i}_{k}_{j}",
                                 "content": fake_tool_result(S, tc['name'], a, 9000 + 31 * i + 7 * k + j)})
            rec["wall"] = time.monotonic() - t0
            return rec
        return run
    outs, wall = run_parallel(S, [agent(i) for i in range(n)])
    for rec in outs:
        tt = rec['turns'][1:] if depth_k else rec['turns']   # с историей первый ход = загрузка истории, его считаем отдельно
        ttfts = [t['ttft_any'] for t in tt if t['ttft_any'] is not None]
        walls = sorted(t['turn_wall'] for t in tt if t.get('turn_wall'))
        tgs = [t['pred_tps'] for t in tt if t.get('pred_tps')]
        print("  %-10s ходов=%d валидных=%d невалидных=%d ответил=%s время=%.1f с | первый ход %s с | TTFT хода: медиана=%s макс=%s | ход целиком: медиана=%s макс=%s | генерация медиана %s ток/с" % (
            rec['tag'], len(rec['turns']), rec['valid'], rec['invalid'], rec['answered'], rec['wall'],
            fmt_t(rec['turns'][0].get('turn_wall') if rec['turns'] else None),
            fmt_t(sorted(ttfts)[len(ttfts) // 2] if ttfts else None), fmt_t(max(ttfts) if ttfts else None),
            fmt_t(walls[len(walls) // 2] if walls else None), fmt_t(walls[-1] if walls else None),
            ('%.1f' % sorted(tgs)[len(tgs) // 2]) if tgs else '-'), flush=True)
        res.append(rec)
    print(f"  -> {n} агентов закончили за {wall:.1f} с", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1'); ap.add_argument('--port', type=int, default=8096)
    ap.add_argument('--model', default='x'); ap.add_argument('--label', required=True)
    ap.add_argument('--scen', default='single,conc,stall,tools'); ap.add_argument('--nmax', type=int, default=4)
    ap.add_argument('--think-mode', default='effort', choices=['effort', 'kwargs'])
    ap.add_argument('--tools-think', default='low')
    ap.add_argument('--depths', default='32,64,128,192,256')
    ap.add_argument('--deep-k', type=int, default=120)
    ap.add_argument('--deep-turns', type=int, default=4)
    ap.add_argument('--stagger', type=float, default=20.0)
    a = ap.parse_args()
    S = Srv(a.host, a.port, a.model, a.think_mode)
    props = S.get_json('/props')
    print("===== agentbench %s %s | build %s | slots %s | n_ctx/slot %s | corpus %d chars from %d files" % (
        a.label, time.strftime('%Y-%m-%dT%H:%M:%S'), props.get('build_info'), props.get('total_slots'),
        (props.get('default_generation_settings') or {}).get('n_ctx'), len(CORPUS), len(CORPUS_FILES)), flush=True)
    print("  символов на токен: %.2f" % S.calibrate(), flush=True)
    res = []
    print("== прогрев ==", flush=True)
    S.chat_stream([{"role": "user", "content": "Привет"}], 16, 'off', tag='warmup')
    for sc in a.scen.split(','):
        if sc == 'single': scen_single(S, res)
        elif sc == 'conc': scen_conc(S, res, a.nmax)
        elif sc == 'dconc': scen_dconc(S, res, a.nmax)
        elif sc == 'depth': scen_depth(S, res, [int(x) for x in a.depths.split(',')])
        elif sc == 'deep': scen_deep_agents(S, res, a.nmax, a.deep_k, a.deep_turns, a.stagger)
        elif sc == 'stall': scen_stall(S, res, a.nmax)
        elif sc == 'tools': scen_tools(S, res, a.nmax, think=a.tools_think)
        elif sc == 'tooldeep': scen_tools(S, res, a.nmax, think=a.tools_think, depth_k=a.deep_k, stagger=a.stagger)
    outp = os.path.expanduser(f'~/flashnext-qsa/agentbench-{a.label}.json')
    json.dump({"label": a.label, "props": {k: props.get(k) for k in ('build_info', 'total_slots', 'model_alias')}, "results": res},
              open(outp, 'w'), ensure_ascii=False, indent=1, default=str)
    print("===== сохранено:", outp, flush=True)


if __name__ == '__main__':
    main()
