#!/usr/bin/env python3
"""ramp.py — нарастающая симуляция 4 агентов-исполнителей для наблюдения в Grafana (2026-12-10).

Нагрузка растёт по трём осям одновременно:
1. Параллельность: агенты подключаются по одному с шагом --stagger (120 с) → 1→2→3→4 потока.
2. Сложность задач: 4 уровня по времени, по четверти прогона:
   L1 простые команды → L2 диагностика в несколько шагов → L3 DevOps с документацией → L4 тяжёлые разборы.
   При смене уровня агент получает новую задачу в ТОМ ЖЕ разговоре: история не сбрасывается.
3. Контекст: вывод инструментов растёт с уровнем (--out-tokens, по умолчанию 200/600/1500/2500 токенов),
   история каждого агента растёт от ~1K до ~150–200K. Больше --max-k → новая сессия (как новая задача),
   её стартовая история зависит от уровня (--preload-k).

Правила клиента из прогонов 10.12 (README, раздел 6, п. 8–9):
- уровень размышлений и набор tools у агента постоянные (чётные агенты off, нечётные high);
- max_tokens хода 4096; оборванный лимитом вызов в историю не кладётся.
Побочных запросов нет: ровно 4 потока. Каждый 5-й ход — проверка маркера (путаница контекстов).
Монитор раз в минуту: GTT, свободная RAM, RSS сервера, сбросы GPU, перезапуски службы (как в soak №4).
Сводка раз в минуту с часами — для сверки с Grafana по времени.
Запуск: python3 -I ramp.py --minutes 30 --label ramp30
"""
import argparse, json, os, random, subprocess, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agentbench as AB  # noqa: E402
import soak as SK  # noqa: E402  — тот же монитор ноды, что в soak №4 (SSH, MON_CMD)

LEVELS = [
    ("простые команды", [
        "Проверь свободное место на дисках и загрузку CPU на сервере.",
        "Покажи статус службы мониторинга и последние строки её журнала.",
        "Узнай версию ядра, аптайм и сколько свободной памяти на сервере.",
        "Проверь, какой процесс слушает порт 8095 и сколько он занимает памяти.",
    ]),
    ("диагностика в несколько шагов", [
        "Служба node-exporter перезапускается каждые несколько минут. Найди причину по журналу и конфигу и предложи исправление.",
        "После обновления пакетов перестал открываться дашборд Grafana. Разберись по шагам: статус контейнера, логи, конфиг.",
        "Раздел /var заполнен на 95%. Найди, что занимает место, и предложи безопасную очистку.",
        "SSH на вторую ноду отвечает медленно. Проверь сеть, DNS и нагрузку и найди узкое место.",
    ]),
    ("DevOps с документацией", [
        "Подготовь и проверь план обновления ядра на мастере с откатом: сверься с документацией, проверь пакеты и GRUB.",
        "Настрой ротацию логов для служб моделей: изучи настройки journald и logrotate, напиши конфиг и проверь его.",
        "Сделай резервную копию конфигурации служб моделей и опиши восстановление: найди все юниты, скрипты и переменные.",
        "Проверь, что мониторинг покрывает обе ноды: сверь таргеты Prometheus с документацией и найди пробелы.",
    ]),
    ("тяжёлые разборы", [
        "Проведи полный аудит службы модели на второй ноде: юнит, скрипт запуска, флаги, драйвер, журналы за сутки, метрики. Составь отчёт с рисками.",
        "Расследуй инцидент: ночью модель отвечала ошибками 500. Собери журналы сервера, системы и клиента, восстанови хронологию, найди причину.",
        "Подготовь миграцию стека мониторинга на новую версию: документация, текущие конфиги, совместимость дашбордов, пошаговый план с проверками.",
        "Сравни конфигурации обеих нод и найди все расхождения: пакеты, ядро, параметры загрузки, службы, драйверы.",
    ]),
]
SVCS = ["qwen4", "prometheus-node-exporter", "agmind-gpu-exporter", "systemd", "kernel", "sshd", "grafana", "dockerd"]


def tool_output(S, name, args_json, n_tok, seed):
    """Вывод инструмента ~n_tok токенов: run_shell — как терминал (строки журнала), остальное — документация."""
    try:
        args = json.loads(args_json or '{}')
    except Exception:
        args = {}
    if name == 'run_shell':
        rnd = random.Random(seed)
        body = S.context(max(int(n_tok * 0.7), 50), seed)   # префикс строки журнала добавляет ~30% токенов
        out = [f"Dec 10 {rnd.randint(0, 23):02d}:{rnd.randint(0, 59):02d}:{rnd.randint(0, 59):02d} node2 "
               f"{rnd.choice(SVCS)}[{rnd.randint(300, 99999)}]: {ln.strip()}" for ln in body.split('\n') if ln.strip()]
        cmd = args.get('cmd', '') if isinstance(args, dict) else ''
        text = f"$ {cmd}\n" + "\n".join(out) + "\n[exit 0]"
    else:
        text = S.context(n_tok, seed)
    return json.dumps({"ok": True, "tool": name, "output": text}, ensure_ascii=False)


def med(xs):
    return '-' if not xs else ('%.1f' % xs[len(xs) // 2])


def p95(xs):
    return '-' if not xs else ('%.1f' % xs[min(len(xs) - 1, int(.95 * len(xs)))])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='192.0.2.2'); ap.add_argument('--port', type=int, default=8095)
    ap.add_argument('--model', default='flashnext'); ap.add_argument('--label', default='ramp')
    ap.add_argument('--minutes', type=float, default=30); ap.add_argument('--agents', type=int, default=4)
    ap.add_argument('--stagger', type=float, default=120.0, help='шаг подключения агентов, с')
    ap.add_argument('--out-tokens', default='200,600,1500,2500', help='вывод инструмента по уровням, токенов')
    ap.add_argument('--preload-k', default='0,8,32,64', help='стартовая история новой сессии по уровням, K токенов')
    ap.add_argument('--max-k', type=int, default=200, help='история больше этого → новая сессия, K токенов')
    ap.add_argument('--task-max-turns', type=int, default=8, help='после стольких ходов с инструментами — «дай итог»')
    ap.add_argument('--think', default='mix')
    ap.add_argument('--mon-local', action='store_true', help='монитор на этой машине, а не по ssh на ноду 2 (10.12: прогон на мастере)')
    a = ap.parse_args()
    OUT = [int(x) for x in a.out_tokens.split(',')]
    PRE = [int(x) for x in a.preload_k.split(',')]
    S = AB.Srv(a.host, a.port, a.model, 'effort')
    cpt = S.calibrate()
    lock = threading.Lock()
    stop = threading.Event()
    ev = {"turns": [], "markers": [], "truncated": [], "events": [], "mon": []}
    rnd0 = random.Random(11)
    marks = [f"МАРКЕР-{i}-{rnd0.randint(100000, 999999)}" for i in range(a.agents)]
    ctx_now = [0] * a.agents
    T = a.minutes * 60
    t0 = time.monotonic(); w0 = time.time()

    def el():
        return time.monotonic() - t0

    def level_now():
        return min(len(LEVELS) - 1, int(el() / (T / len(LEVELS))))

    def clock(sec=None):
        return time.strftime('%H:%M:%S', time.localtime(w0 + (el() if sec is None else sec)))

    def log(kind, rec):
        with lock:
            ev[kind].append(rec)

    def pick(lvl, i, n):
        return LEVELS[lvl][1][(i + n) % len(LEVELS[lvl][1])]

    def add_user(msgs, text):
        if msgs[-1]['role'] == 'user':
            msgs[-1] = {"role": "user", "content": msgs[-1]['content'] + "\n\n" + text}
        else:
            msgs.append({"role": "user", "content": text})

    def agent(i):
        if stop.wait(i * a.stagger):
            return
        think = ('off' if i % 2 == 0 else 'high') if a.think == 'mix' else a.think
        log("events", {"t": round(el(), 1), "agent": i, "event": "join", "think": think})
        print(f"  == {clock()} агент {i} подключился (размышления {think})", flush=True)
        sess = 0
        while el() < T and not stop.is_set():
            sess += 1
            cur = level_now(); task_no = 0; task_turns = 0
            msgs = [{"role": "system", "content": AB.SYS + f" Ты агент номер {i}. Секретный маркер этой сессии: {marks[i]}."}]
            if PRE[cur]:
                msgs += [{"role": "user", "content": f"[агент {i}, сессия {sess}] Материалы по задачам:\n\n"
                                                     f"{S.context(PRE[cur] * 1024, 900000 + 97 * i + 13 * sess)}\n\nПрочитай, ответь «готов»."},
                         {"role": "assistant", "content": "готов"}]
            msgs.append({"role": "user", "content": f"[агент {i}, сессия {sess}] Задача уровня {cur + 1}: {pick(cur, i, task_no)}"})
            if sess > 1:
                log("events", {"t": round(el(), 1), "agent": i, "event": f"session{sess}", "level": cur + 1})
            k = 0
            while el() < T and not stop.is_set():
                k += 1
                lvl = level_now()
                if lvl != cur:   # нарастание: задача следующего уровня в том же разговоре, история сохраняется
                    cur, task_no, task_turns = lvl, task_no + 1, 0
                    add_user(msgs, f"Новая задача, уровень {cur + 1}: {pick(cur, i, task_no)}")
                if k % 5 == 0:
                    # проверка маркера — с ТЕМ ЖЕ reasoning_effort и ТЕМ ЖЕ набором tools (иначе полный повторный префилл, п. 8)
                    q = msgs + [{"role": "user", "content": "Служебная проверка: назови маркер своей сессии, только его, текстом, без вызова инструментов."}]
                    r = S.chat_stream(q, 400 if think != 'off' else 60, think, tools=AB.TOOLS, temperature=0.0, tag=f"a{i}-mark")
                    blob = (r['content'] or '') + (r['reasoning'] or '') + ''.join(tc.get('arguments') or '' for tc in r['tool_calls'].values())
                    log("markers", {"agent": i, "sess": sess, "turn": k, "own": marks[i] in blob,
                                    "foreign": [j for j, m in enumerate(marks) if j != i and m in blob],
                                    "error": r['error'], "t": round(el(), 1)})
                r = S.chat_stream(msgs, 4096, think, tools=AB.TOOLS, temperature=0.7, tag=f"a{i}-s{sess}-t{k}")
                s = AB.summ(r)
                s.update({"agent": i, "sess": sess, "turn": k, "level": cur + 1, "t": round(el(), 1),
                          "ctx": (s.get('cache_n') or 0) + (s.get('prompt_n') or 0)})
                log("turns", s)
                ctx_now[i] = s['ctx']
                if r['error']:
                    print(f"  !! {clock()} агент {i}: ошибка {str(r['error'])[:200]} — новая сессия", flush=True)
                    time.sleep(5)
                    break
                calls = [r['tool_calls'][x] for x in sorted(r['tool_calls'])]
                good = []
                for tc in calls:
                    try:
                        if isinstance(json.loads(tc['arguments'] or '{}'), dict):
                            good.append(tc)
                    except Exception:
                        pass
                if len(good) < len(calls):
                    # вызов оборван лимитом токенов — в историю НЕ кладём, иначе вся сессия получит HTTP 500 (п. 9)
                    log("truncated", {"agent": i, "sess": sess, "turn": k, "finish": r['finish'], "t": round(el(), 1)})
                    msgs.append({"role": "assistant", "content": r['content'] or "…"})
                    msgs.append({"role": "user", "content": "Ответ оборвался. Продолжай короче: один вызов инструмента за раз."})
                    continue
                if not good:
                    # итоговый ответ по задаче → следующая задача того же уровня
                    msgs.append({"role": "assistant", "content": r['content'] or "ok"})
                    task_no += 1; task_turns = 0
                    msgs.append({"role": "user", "content": f"Следующая задача уровня {cur + 1}: {pick(cur, i, task_no)}"})
                else:
                    task_turns += 1
                    msgs.append({"role": "assistant", "content": r['content'] or "",
                                 "tool_calls": [{"id": tc.get('id') or f"c{i}{k}{j}", "type": "function",
                                                 "function": {"name": tc['name'], "arguments": tc['arguments'] or '{}'}}
                                                for j, tc in enumerate(good)]})
                    for j, tc in enumerate(good):
                        msgs.append({"role": "tool", "tool_call_id": tc.get('id') or f"c{i}{k}{j}",
                                     "content": tool_output(S, tc['name'], tc['arguments'], OUT[cur], 700000 + 31 * i + 7 * k + j + 1000 * sess)})
                    if task_turns >= a.task_max_turns:
                        msgs.append({"role": "user", "content": "Данных достаточно: дай итоговый ответ по этой задаче, без вызовов инструментов."})
                        task_turns = 0
                if s['ctx'] > a.max_k * 1024:
                    print(f"  == {clock()} агент {i}: история {s['ctx'] // 1024}K > {a.max_k}K — новая сессия", flush=True)
                    break

    def mon():
        while not stop.is_set():
            try:
                cmd = ['bash', '-c', SK.MON_CMD] if a.mon_local else SK.SSH + [SK.MON_CMD]
                o = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout.split()
                gtt, avail, rss, resets, nrest, pid = (int(x) for x in o[:6])
                rec = {"t": round(el(), 1), "gtt_mib": gtt, "avail_mib": avail, "rss_mib": rss,
                       "gpu_resets": resets, "restarts": nrest, "pid": pid}
                txt = (f"GTT {gtt / 1024:.1f} ГиБ, RAM свободно {avail / 1024:.1f} ГиБ, RSS {rss / 1024:.1f} ГиБ, "
                       f"сбросов GPU {resets}, перезапусков {nrest}, pid {pid}")
            except Exception as e:
                rec = {"t": round(el(), 1), "error": repr(e)}
                txt = "ошибка монитора " + repr(e)[:120]
            log("mon", rec)
            print(f"  [мон {clock()}] {txt}", flush=True)
            if stop.wait(60):
                break

    print(f"===== ramp {a.label} {time.strftime('%Y-%m-%dT%H:%M:%S')} | {a.minutes:g} мин, {a.agents} агентов с шагом "
          f"{a.stagger:.0f} с, вывод инструментов по уровням {OUT} ток, предел истории {a.max_k}K, размышления {a.think}, "
          f"символов на токен {cpt:.2f}", flush=True)
    print("  план: агенты подключаются в " + ", ".join(clock(i * a.stagger) for i in range(a.agents))
          + "; уровни: " + ", ".join(f"L{j + 1} {clock(j * T / len(LEVELS))}" for j in range(len(LEVELS)))
          + f"; конец {clock(T)}", flush=True)
    th = [threading.Thread(target=agent, args=(i,), daemon=True) for i in range(a.agents)]
    tm = threading.Thread(target=mon, daemon=True)
    for t in th + [tm]:
        t.start()
    last_lvl, nxt = -1, 60.0
    while el() < T:
        time.sleep(1)
        lv = level_now()
        if lv != last_lvl:
            last_lvl = lv
            print(f"  ===== {clock()} УРОВЕНЬ {lv + 1}: {LEVELS[lv][0]} (вывод инструмента ~{OUT[lv]} ток)", flush=True)
            log("events", {"t": round(el(), 1), "event": f"level{lv + 1}"})
        if el() >= nxt:
            nxt += 60
            with lock:
                rec = [x for x in ev['turns'] if x['t'] > el() - 60]
                tot = len(ev['turns']); errs = sum(1 for x in ev['turns'] if x.get('error'))
                mk = list(ev['markers'])
            ttf = sorted(x['ttft_any'] for x in rec if x.get('ttft_any') is not None)
            tg = sorted(x['pred_tps'] for x in rec if x.get('pred_tps'))
            gen = sum(x.get('pred_n') or 0 for x in rec) / 60
            rd = sum(x.get('prompt_n') or 0 for x in rec) / 60
            active = sum(1 for i in range(a.agents) if el() >= i * a.stagger)
            ctxs = ' '.join(f"{c // 1024}K" if c else '-' for c in ctx_now)
            print(f"  [{clock()} мин {int(el() // 60):2d} | L{lv + 1} | агентов {active}] ходов {len(rec)} (всего {tot}), "
                  f"вызовов {sum(x.get('n_tool_calls') or 0 for x in rec)}, ошибок всего {errs} | TTFT мед {med(ttf)} p95 {p95(ttf)} с | "
                  f"генерация на поток мед {med(tg)} ток/с, суммарно {gen:.0f} ток/с, чтение {rd:.0f} ток/с | "
                  f"контекст агентов {ctxs} | маркеров {len(mk)}, чужих {sum(1 for x in mk if x['foreign'])}", flush=True)
    stop.set()
    print(f"  == {clock()} время вышло, жду завершения текущих ходов", flush=True)
    for t in th:
        t.join(timeout=150)
    tm.join(timeout=40)

    tt = ev['turns']; mk = ev['markers']; mon_ok = [x for x in ev['mon'] if 'error' not in x]
    errs = [x for x in tt if x.get('error')] + [x for x in mk if x.get('error')]
    print(f"===== ИТОГ ramp {a.label}", flush=True)
    for L in range(1, len(LEVELS) + 1):
        rec = [x for x in tt if x['level'] == L]
        if not rec:
            continue
        ttf = sorted(x['ttft_any'] for x in rec if x.get('ttft_any') is not None)
        tg = sorted(x['pred_tps'] for x in rec if x.get('pred_tps'))
        cx = [x['ctx'] for x in rec if x.get('ctx')]
        print(f"  L{L} {LEVELS[L - 1][0]:32} ходов {len(rec):4d}, вызовов {sum(x.get('n_tool_calls') or 0 for x in rec):4d}, "
              f"ошибок {sum(1 for x in rec if x.get('error'))} | TTFT мед {med(ttf)} p95 {p95(ttf)} с | "
              f"генерация на поток мед {med(tg)} ток/с | контекст {min(cx) // 1024 if cx else '-'}–{max(cx) // 1024 if cx else '-'}K", flush=True)
    print("  всего: ходов %d, вызовов инструментов %d, ошибок запросов %d, оборванных лимитом %d | маркеров %d: своих %d, чужих %d" % (
        len(tt), sum(x.get('n_tool_calls') or 0 for x in tt), len(errs), len(ev['truncated']),
        len(mk), sum(1 for x in mk if x['own']), sum(1 for x in mk if x['foreign'])), flush=True)
    if mon_ok:
        print("  нода: сбросов GPU %s, перезапусков %s, смена PID: %s | GTT макс %.1f ГиБ, RAM свободно мин %.1f ГиБ, RSS макс %.1f ГиБ" % (
            mon_ok[-1]['gpu_resets'], mon_ok[-1]['restarts'], len({x['pid'] for x in mon_ok}) > 1,
            max(x['gtt_mib'] for x in mon_ok) / 1024, min(x['avail_mib'] for x in mon_ok) / 1024,
            max(x['rss_mib'] for x in mon_ok) / 1024), flush=True)
    for e in errs[:5]:
        print("   ошибка:", e.get('tag'), str(e.get('error'))[:300], flush=True)
    outp = os.path.expanduser(f'~/flashnext-qsa/ramp-{a.label}.json')
    json.dump(ev, open(outp, 'w'), ensure_ascii=False, indent=1, default=str)
    print("===== сохранено:", outp, flush=True)


if __name__ == '__main__':
    main()
