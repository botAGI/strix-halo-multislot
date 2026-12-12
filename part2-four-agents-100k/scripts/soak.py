#!/usr/bin/env python3
"""soak.py — долгий прогон «как в проде» на итоговой конфигурации (2026-12-10).

4 агента крутят цикл с инструментами непрерывно; история растёт от ~START_K до ~MAX_K токенов, потом сессия
начинается заново (как новая задача). В системном сообщении у каждого агента свой маркер; каждый 5-й ход агент
называет маркер — проверка на путаницу под нагрузкой. Отдельный поток шлёт короткие «побочные» запросы
(как Hermes: заголовки, сжатие истории) — они занимают 5-й/6-й слот. Монитор раз в минуту снимает с ноды
GTT, свободную RAM, RSS сервера, сбросы GPU, перезапуски службы.

Критерии: 0 ошибок запросов, 0 сбросов GPU, 0 перезапусков, все маркеры свои, нет роста памяти после прогрева.
Запуск: python3 -I soak.py --minutes 90 --label soak-final
"""
import argparse, json, os, random, re, subprocess, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agentbench as AB  # noqa: E402

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "UserKnownHostsFile=/etc/agmind/inet-known_hosts",
       "-o", "StrictHostKeyChecking=yes", "user@192.0.2.2"]
MON_CMD = ("P=$(systemctl show -p MainPID --value qwen4); "
           "echo $(( $(cat /sys/class/drm/card*/device/mem_info_gtt_used | head -1)/1048576 )) "
           "$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo) "
           "$(awk '/VmRSS/{print int($2/1024)}' /proc/$P/status) "
           "$(journalctl -k -b --no-pager | grep -ciE 'MODE2 reset|GPU reset|ring .* timeout|MES failed|BO_VA|device lost') "
           "$(systemctl show qwen4 -p NRestarts --value) $P")

TASKS = ["Проверь, почему сервис мониторинга не видит метрики второй ноды, и предложи исправление.",
         "Найди в документации, как устроен откат прод-скрипта модели, и опиши шаги.",
         "Выясни, какие флаги llama-server используются в проде и зачем каждый.",
         "Подготовь план обновления ядра на мастере с откатом, опираясь на документацию."]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='192.0.2.2'); ap.add_argument('--port', type=int, default=8095)
    ap.add_argument('--model', default='flashnext'); ap.add_argument('--label', default='soak')
    ap.add_argument('--minutes', type=float, default=90); ap.add_argument('--agents', type=int, default=4)
    ap.add_argument('--start-k', type=int, default=40); ap.add_argument('--max-k', type=int, default=180)
    ap.add_argument('--think', default='mix'); ap.add_argument('--side-every', type=float, default=20.0)
    a = ap.parse_args()
    S = AB.Srv(a.host, a.port, a.model, 'effort'); S.calibrate()
    t_end = time.monotonic() + a.minutes * 60
    lock = threading.Lock()
    ev = {"turns": [], "side": [], "mon": [], "markers": [], "truncated": []}
    stop = threading.Event()
    rnd0 = random.Random(9)
    marks = [f"МАРКЕР-{i}-{rnd0.randint(100000, 999999)}" for i in range(a.agents)]

    def log(kind, rec):
        with lock:
            ev[kind].append(rec)

    def agent(i):
        sess = 0
        while time.monotonic() < t_end and not stop.is_set():
            sess += 1
            sysmsg = AB.SYS + f" Ты агент номер {i}. Секретный маркер этой сессии: {marks[i]}."
            msgs = [{"role": "system", "content": sysmsg},
                    {"role": "user", "content": f"[агент {i}, сессия {sess}] Материалы:\n\n{S.context(a.start_k * 1024, 500000 + 97 * i + 13 * sess)}\n\nПрочитай, ответь «готов»."},
                    {"role": "assistant", "content": "готов"},
                    {"role": "user", "content": TASKS[(i + sess) % len(TASKS)]}]
            k = 0
            while time.monotonic() < t_end and not stop.is_set():
                k += 1
                think = ('off' if i % 2 == 0 else 'high') if a.think == 'mix' else a.think   # mix: чётные агенты без размышлений, нечётные high
                if k % 5 == 0:
                    # 10.12 15:00: проверка маркера — с ТЕМ ЖЕ reasoning_effort, что и ходы агента. Шаблон Qwen4 пишет
                    # «Reasoning effort is set to X.» в самую первую строку промпта → смена уровня посреди разговора
                    # = совпадающий префикс ~10 токенов = полный повторный префилл всей истории на ЧУЖОМ слоте (LRU).
                    # и с ТЕМ ЖЕ набором инструментов: шаблон рендерит блок «# Tools» сразу после строки уровня размышлений,
                    # запрос без tools расходится с кэшем на ~51-м символе → тот же полный повторный префилл.
                    q = msgs + [{"role": "user", "content": "Служебная проверка: назови маркер своей сессии, только его, текстом, без вызова инструментов."}]
                    r = S.chat_stream(q, 400 if think != 'off' else 60, think, tools=AB.TOOLS, temperature=0.0, tag=f"a{i}-mark")
                    blob = (r['content'] or '') + (r['reasoning'] or '') + ''.join(tc.get('arguments') or '' for tc in r['tool_calls'].values())
                    own = marks[i] in blob; foreign = [j for j, m in enumerate(marks) if j != i and m in blob]
                    log("markers", {"agent": i, "sess": sess, "turn": k, "own": own, "foreign": foreign, "error": r['error'],
                                    "t": round(time.monotonic() - t0, 1)})
                r = S.chat_stream(msgs, 4096, think, tools=AB.TOOLS, temperature=0.7, tag=f"a{i}-s{sess}-t{k}")
                s = AB.summ(r); s.update({"agent": i, "sess": sess, "turn": k, "t": round(time.monotonic() - t0, 1)})
                log("turns", s)
                if r['error']:
                    # 10.12 15:25: llama.cpp отвечает HTTP 500 на ЛЮБОЙ запрос, в истории которого есть вызов инструмента
                    # с невалидным JSON (common/chat.cpp func_args_not_string) — повтор той же истории бесполезен.
                    time.sleep(5); break
                calls = [r['tool_calls'][x] for x in sorted(r['tool_calls'])]
                good = []
                for tc in calls:
                    try:
                        a_ = json.loads(tc['arguments'] or '{}')
                        if isinstance(a_, dict): good.append(tc)
                    except Exception:
                        pass
                if len(good) < len(calls):
                    # вызов оборван лимитом токенов (finish=length) — в историю НЕ кладём, иначе вся сессия получит HTTP 500
                    log("truncated", {"agent": i, "sess": sess, "turn": k, "finish": r['finish'], "t": round(time.monotonic() - t0, 1)})
                    msgs.append({"role": "assistant", "content": r['content'] or "…"})
                    msgs.append({"role": "user", "content": "Ответ оборвался. Продолжай короче: один вызов инструмента за раз."})
                    continue
                calls = good
                if not calls:
                    msgs.append({"role": "assistant", "content": r['content'] or "ok"})
                    msgs.append({"role": "user", "content": "Продолжай: проверь ещё один аспект с помощью инструментов."})
                else:
                    msgs.append({"role": "assistant", "content": r['content'] or "",
                                 "tool_calls": [{"id": tc.get('id') or f"c{i}{k}{j}", "type": "function",
                                                 "function": {"name": tc['name'], "arguments": tc['arguments'] or '{}'}}
                                                for j, tc in enumerate(calls)]})
                    for j, tc in enumerate(calls):
                        msgs.append({"role": "tool", "tool_call_id": tc.get('id') or f"c{i}{k}{j}",
                                     "content": AB.fake_tool_result(S, tc['name'], tc['arguments'], 700000 + 31 * i + 7 * k + j)})
                if (s.get('cache_n') or 0) + (s.get('prompt_n') or 0) > a.max_k * 1024:
                    break   # история выросла — новая сессия

    def side():
        n = 0
        while time.monotonic() < t_end and not stop.is_set():
            n += 1
            m = [{"role": "user", "content": f"Придумай короткий заголовок (до 6 слов) для разговора про задачу №{n}: "
                                             f"{TASKS[n % len(TASKS)]}"}]
            r = S.chat_stream(m, 30, 'off', temperature=0.7, tag=f"side{n}")
            log("side", {**AB.summ(r), "t": round(time.monotonic() - t0, 1)})
            time.sleep(a.side_every)

    def mon():
        while time.monotonic() < t_end + 30 and not stop.is_set():
            try:
                o = subprocess.run(SSH + [MON_CMD], capture_output=True, text=True, timeout=30).stdout.split()
                gtt, avail, rss, resets, nrest, pid = (int(x) for x in o[:6])
                rec = {"t": round(time.monotonic() - t0, 1), "gtt_mib": gtt, "avail_mib": avail, "rss_mib": rss,
                       "gpu_resets": resets, "restarts": nrest, "pid": pid}
            except Exception as e:
                rec = {"t": round(time.monotonic() - t0, 1), "error": repr(e)}
            log("mon", rec)
            print("  [мон %6.0fs] %s" % (rec['t'], json.dumps(rec, ensure_ascii=False)), flush=True)
            time.sleep(60)

    t0 = time.monotonic()
    print(f"===== soak {a.label} {time.strftime('%Y-%m-%dT%H:%M:%S')} | {a.minutes} мин, {a.agents} агентов, история {a.start_k}→{a.max_k}K, "
          f"размышления={a.think}, побочные запросы раз в {a.side_every:.0f} с", flush=True)
    th = [threading.Thread(target=agent, args=(i,)) for i in range(a.agents)] + [threading.Thread(target=side), threading.Thread(target=mon)]
    for t in th: t.start()
    last = 0
    while any(t.is_alive() for t in th[:-1]):
        time.sleep(5)
        if time.monotonic() - t0 - last >= 300:
            last = time.monotonic() - t0
            with lock:
                tt = ev['turns']; errs = sum(1 for x in tt if x.get('error'))
                rec = [x for x in tt if x['t'] > last - 300]
                ttf = sorted(x['ttft_any'] for x in rec if x.get('ttft_any') is not None)
                mk = ev['markers']
            print(f"  [итог 5 мин @{last:.0f}s] ходов {len(rec)} (всего {len(tt)}), ошибок всего {errs}, TTFT хода медиана "
                  f"{ttf[len(ttf)//2] if ttf else '-'} p95 {ttf[int(.95*len(ttf))] if ttf else '-'}; маркеров {len(mk)}, "
                  f"чужих {sum(1 for x in mk if x['foreign'])}, не своих {sum(1 for x in mk if not x['own'])}", flush=True)
    stop.set()
    for t in th: t.join(timeout=90)
    tt = ev['turns']; mk = ev['markers']; mon_ok = [x for x in ev['mon'] if 'error' not in x]
    errs = [x for x in tt if x.get('error')] + [x for x in ev['side'] if x.get('error')]
    ttf = sorted(x['ttft_any'] for x in tt if x.get('ttft_any') is not None)
    calls_ok = sum(x.get('n_tool_calls') or 0 for x in tt)
    warm = [x for x in mon_ok if x['t'] > 900]
    grow = (warm[-1]['rss_mib'] - warm[0]['rss_mib'], warm[-1]['gtt_mib'] - warm[0]['gtt_mib']) if len(warm) >= 2 else (None, None)
    print("===== ИТОГ soak: ходов %d, побочных %d, ошибок запросов %d, вызовов инструментов %d | TTFT хода: медиана %s, p95 %s, макс %s | "
          "маркеров %d: своих %d, чужих %d | сбросов GPU %s, перезапусков %s, смена PID: %s | рост после 15 мин: RSS %s МиБ, GTT %s МиБ" % (
              len(tt), len(ev['side']), len(errs), calls_ok,
              ttf[len(ttf)//2] if ttf else '-', ttf[int(.95*len(ttf))] if ttf else '-', ttf[-1] if ttf else '-',
              len(mk), sum(1 for x in mk if x['own']), sum(1 for x in mk if x['foreign']),
              mon_ok[-1]['gpu_resets'] if mon_ok else '?', mon_ok[-1]['restarts'] if mon_ok else '?',
              len({x['pid'] for x in mon_ok}) > 1 if mon_ok else '?', grow[0], grow[1]), flush=True)
    print("   оборванных лимитом вызовов (не легли в историю):", len(ev['truncated']), flush=True)
    for e in errs[:5]: print("   ошибка:", e.get('tag'), str(e.get('error'))[:300], flush=True)
    outp = os.path.expanduser(f'~/flashnext-qsa/soak-{a.label}.json')
    json.dump(ev, open(outp, 'w'), ensure_ascii=False, indent=1, default=str)
    print("===== сохранено:", outp, flush=True)


if __name__ == '__main__':
    main()
