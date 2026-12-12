#!/usr/bin/env python3
"""accbench.py — проверка ТОЧНОСТИ llama-server (2026-12-10), парный к agentbench.py (скорость).

Сценарии:
  lp       — 24 промпта по одному, жадно, 384 токена, top-5 logprobs. Сохраняет токены и вероятности,
             чтобы сравнить два прогона (MTP вкл/выкл, драйвер A/B) командой `--compare A.json B.json`.
             Шум «тот же конфиг дважды» меряется так же — это нижняя граница расхождений.
  niah     — иголки в стоге: в реальную документацию глубиной d вставлено 24 записи «узел — 7-значный код»,
             три вопроса по 8 узлов (+2 узла, которых в тексте нет: ждём «нет», а не выдумку).
  niahpar  — N агентов одновременно, у каждого свой стог ~K токенов и свои иголки; заодно ловит
             перемешивание контекстов между слотами (код чужого агента в ответе).
  gsm8k    — школьная математика (openai/grade-school-math test), рассуждения по умолчанию сервера, N параллельно.
  mmlupro  — MMLU-Pro, стратифицированно по 14 категориям, рассуждения по умолчанию сервера.
Только стандартная библиотека; Srv и корпус берутся из agentbench.py (тот же каталог).
"""
import argparse, glob, json, math, os, random, re, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agentbench as AB  # noqa: E402

DATA = '/tmp/acc-data'


def post(S, payload, timeout=3600):
    c = S._conn(timeout)
    t0 = time.monotonic()
    c.request('POST', '/v1/chat/completions', body=json.dumps(payload), headers={"Content-Type": "application/json"})
    r = c.getresponse(); b = r.read(); c.close()
    wall = time.monotonic() - t0
    if r.status != 200:
        return {"error": f"HTTP {r.status}: {b[:300]!r}", "wall": wall}
    d = json.loads(b); d['wall'] = wall
    return d


# ---------------------------------------------------------------- lp
LP_PROMPTS = [
    "Напиши функцию на Python, которая проверяет, является ли число простым, с докстрингом и тестами.",
    "Write a Python function that parses an nginx access log line into a dict, with type hints.",
    "Объясни простыми словами, как работает RAID 10 и чем он отличается от RAID 5.",
    "Explain the difference between TCP and UDP for a junior engineer, with three examples.",
    "Напиши bash-скрипт, который архивирует /etc в файл с датой и удаляет архивы старше 14 дней.",
    "Составь пошаговый план миграции PostgreSQL 15 на 17 с минимальным простоем.",
    "Translate into English: «Резервное копирование без проверки восстановления — это не резервное копирование».",
    "Реши задачу и покажи ход решения: поезд проехал 180 км за 2 ч 15 мин. Какова его средняя скорость?",
    "Write a short story (about 250 words) about a lighthouse keeper who finds a radio.",
    "Напиши короткий рассказ (около 250 слов) о горной обсерватории.",
    "Give a JSON object describing a Kubernetes Deployment for nginx with 3 replicas and resource limits.",
    "Перечисли 10 типичных причин, почему контейнер Docker уходит в рестарт-луп, и как диагностировать каждую.",
    "Write a SQL query that returns the top 5 customers by total order value in the last 90 days.",
    "Объясни, что такое смесь экспертов (MoE) в нейросетях и почему она ускоряет инференс.",
    "Напиши systemd unit для сервиса, который должен рестартовать при падении, но не чаще 3 раз в минуту.",
    "Prove that the square root of 2 is irrational.",
    "Составь письмо клиенту с извинением за двухчасовой простой сервиса и планом мер, сухо и по делу.",
    "Write a Rust function that reverses the words in a string without allocating per word where possible.",
]
LP_LONG = [(8, "Кратко перескажи этот документ в пяти пунктах."), (16, "Какие команды или пути упоминаются в тексте? Перечисли до 15."),
           (32, "Summarize the main operational risks described in the text above."), (8, "Найди в тексте противоречия, если они есть."),
           (16, "Составь по этому тексту чек-лист для дежурного инженера."), (32, "Какие версии ПО упомянуты? Перечисли.")]


def scen_lp(S, out, max_tokens, workers=1):
    prompts = [("short", p) for p in LP_PROMPTS]
    for k, q in LP_LONG:
        prompts.append((f"ctx{k}K", AB.SYS and f"Документация ниже.\n\n{S.context(k * 1024, 4242 + k * 7 + len(q))}\n\n{q}"))
    # workers>1: те же промпты, но по `workers` одновременно — декод идёт батчами (как у нескольких агентов сразу)
    def one(ip):
        i, (kind, p) = ip
        payload = {"model": S.model, "messages": [{"role": "user", "content": p}], "max_tokens": max_tokens,
                   "temperature": 0.0, "top_k": 1, "seed": 1, "logprobs": True, "top_logprobs": 5,
                   "reasoning_effort": "off"}
        return i, kind, post(S, payload)
    if workers > 1:
        with ThreadPoolExecutor(workers) as ex:
            results = list(ex.map(one, list(enumerate(prompts))))
    else:
        results = (one(ip) for ip in enumerate(prompts))
    recs = []
    for i, kind, d in results:
        if d.get('error'):
            print(f"  lp[{i}] {kind}: {d['error']}", flush=True); recs.append({"i": i, "kind": kind, "error": d['error']}); continue
        ch = d['choices'][0]; lpc = (ch.get('logprobs') or {}).get('content') or []
        toks = [{"t": x.get('token'), "id": x.get('id'), "lp": x.get('logprob'),
                 "top": [(y.get('token'), y.get('id'), y.get('logprob')) for y in (x.get('top_logprobs') or [])]} for x in lpc]
        t = d.get('timings') or {}
        recs.append({"i": i, "kind": kind, "n": len(toks), "toks": toks, "tg": t.get('predicted_per_second'),
                     "draft_n": t.get('draft_n'), "draft_acc": t.get('draft_n_accepted'), "finish": ch.get('finish_reason')})
        print(f"  lp[{i:2d}] {kind:6s} tokens={len(toks):4d} tg={t.get('predicted_per_second') or 0:.1f} "
              f"draft={t.get('draft_n_accepted')}/{t.get('draft_n')}", flush=True)
    out['lp'] = recs


def lp_compare(fa, fb):
    A = {r['i']: r for r in json.load(open(fa))['lp'] if not r.get('error')}
    B = {r['i']: r for r in json.load(open(fb))['lp'] if not r.get('error')}
    ident = 0; prefix_tot = 0; tok_tot = 0; dlp = []; kls = []; div_margins = []; rows = []
    for i in sorted(set(A) & set(B)):
        a, b = A[i]['toks'], B[i]['toks']
        n = min(len(a), len(b)); j = 0
        same_tok = lambda x, y: (x['id'] == y['id']) if (x.get('id') is not None and y.get('id') is not None) else (x['t'] == y['t'])
        while j < n and same_tok(a[j], b[j]):
            # совпавший токен: разница его logprob и прибл. KL по общим top-5
            dlp.append(abs((a[j]['lp'] or 0) - (b[j]['lp'] or 0)))
            # ключ = id токена (у разных токенов бывает одинаковый текст, напр. ' ' = 220 и 91786)
            pa = {(i_ if i_ is not None else t): lp for t, i_, lp in a[j]['top']}
            pb = {(i_ if i_ is not None else t): lp for t, i_, lp in b[j]['top']}
            kl = sum(math.exp(lp) * (lp - pb[t]) for t, lp in pa.items() if t in pb)
            kls.append(max(kl, 0.0))
            j += 1
        same = (j == len(a) == len(b))
        ident += same; prefix_tot += j; tok_tot += max(len(a), len(b))
        margin = None
        if not same and j < n:
            ta = a[j]['id'] if a[j].get('id') is not None else a[j]['t']
            tb = b[j]['id'] if b[j].get('id') is not None else b[j]['t']
            pa = {(i_ if i_ is not None else t): lp for t, i_, lp in a[j]['top']}
            if tb in pa: margin = pa[ta] - pa[tb]
            div_margins.append(margin)
        rows.append((i, A[i]['kind'], j, len(a), len(b), margin))
    print(f"сравнение {os.path.basename(fa)}  vs  {os.path.basename(fb)}")
    for i, kind, j, la, lb, m in rows:
        print(f"  [{i:2d}] {kind:6s} совпало {j:4d} из {max(la, lb):4d}" + ("" if j == max(la, lb) == la == lb else
              f"  расхождение: разрыв вероятностей у развилки {('%.3f нат' % m) if m is not None else 'вне top-5 (!)'}"))
    dlp.sort(); kls.sort()
    q = lambda v, p: v[min(len(v) - 1, int(p * len(v)))] if v else float('nan')
    print(f"  итог: полностью одинаковых ответов {ident}/{len(rows)}, совпавший префикс {prefix_tot}/{tok_tot} токенов")
    print(f"  |Δlogprob| выбранного токена на совпавшем префиксе: медиана {q(dlp, .5):.4f}, p99 {q(dlp, .99):.4f}, макс {q(dlp, 1):.4f}")
    print(f"  прибл. KL по top-5: среднее {sum(kls) / max(len(kls), 1):.5f}, p99 {q(kls, .99):.5f}, макс {q(kls, 1):.5f}")
    ms = [m for m in div_margins if m is not None]
    print(f"  развилки: {len(div_margins)}, разрыв у развилки (нат): " + (' '.join('%.3f' % m for m in sorted(ms)) or '-') +
          (f"; вне top-5: {len(div_margins) - len(ms)}" if len(ms) < len(div_margins) else ''))


# ---------------------------------------------------------------- niah
ADJ = ["северный", "медный", "тихий", "ржавый", "лунный", "дальний", "синий", "каменный", "ночной", "горный", "старый",
       "быстрый", "янтарный", "сонный", "белый", "полярный", "звонкий", "глухой", "речной", "степной", "морской", "лесной",
       "пыльный", "хрустальный"]
NOUN = ["ястреб", "маяк", "барсук", "клён", "мост", "фонарь", "якорь", "сокол", "утёс", "колодец", "компас", "дельфин",
        "кедр", "пролив", "жёлудь", "ворон", "причал", "лис", "перевал", "бобр", "родник", "филин", "курган", "омут"]


def make_needles(rnd, n, used):
    out = []
    while len(out) < n:
        k = f"{rnd.choice(ADJ)}-{rnd.choice(NOUN)}-{rnd.randint(10, 99)}"
        if k in used: continue
        used.add(k); out.append((k, str(rnd.randint(1_000_000, 9_999_999))))
    return out


def build_haystack(S, d_k, seed, needles):
    rnd = random.Random(seed)
    text = S.context(d_k * 1024 - 1500, seed)
    lines = text.split('\n')
    n = len(needles)
    pos = sorted(min(len(lines) - 1, max(1, int(len(lines) * ((k + 0.5) / n + rnd.uniform(-0.3, 0.3) / n)))) for k in range(n))
    order = list(needles); rnd.shuffle(order)
    for (key, val), p in sorted(zip(order, pos), key=lambda x: -x[1]):
        lines.insert(p, f"Служебная запись: код доступа к узлу «{key}» — {val}.")
    depth_of = {}
    tot = len(lines)
    for idx, ln in enumerate(lines):
        m = re.match(r"Служебная запись: код доступа к узлу «([^»]+)»", ln)
        if m: depth_of[m.group(1)] = idx / tot
    return '\n'.join(lines), depth_of


def ask_niah(S, hay, ask, think, tag):
    q = ("В тексте выше спрятаны служебные записи с кодами доступа к узлам. Назови коды для узлов: " +
         ', '.join(f"«{k}»" for k in ask) +
         ". Ответь строго списком: одна строка на узел, в виде «имя-узла — код». Если записи для узла в тексте нет, "
         "напиши «имя-узла — нет». Без пояснений.")
    payload = {"model": S.model, "messages": [{"role": "system", "content": "Ты внимательный ассистент. Отвечай по-русски."},
                                              {"role": "user", "content": f"Документ:\n\n{hay}\n\n{q}"}],
               "max_tokens": 600 if think == 'off' else 12000, "temperature": 0.0, "top_k": 1}
    payload.update(S.think_fields(think))
    d = post(S, payload)
    if d.get('error'): return None, d
    return d['choices'][0]['message'].get('content') or '', d


def score_niah(ans, ask, truth, absent, foreign):
    res = {"ok": 0, "wrong": 0, "miss": 0, "absent_ok": 0, "absent_fab": 0, "foreign": 0, "details": []}
    lines = (ans or '').split('\n')
    for k in ask:
        ln = next((l for l in lines if k in l), '')
        nums = re.findall(r"\d{7}", ln)
        if k in absent:
            if nums: res["absent_fab"] += 1; res["details"].append((k, 'выдумал', nums[0]))
            else: res["absent_ok"] += 1
            continue
        if not nums: res["miss"] += 1; res["details"].append((k, 'нет ответа', ln[:60])); continue
        if nums[0] == truth[k]: res["ok"] += 1
        else:
            res["wrong"] += 1; res["details"].append((k, 'неверно', nums[0], truth[k]))
            if nums[0] in foreign: res["foreign"] += 1
    return res


def scen_niah(S, out, depths, think):
    recs = []
    for d in depths:
        rnd = random.Random(777 + d); used = set()
        needles = make_needles(rnd, 24, used); absent = make_needles(rnd, 6, used)
        truth = dict(needles)
        hay, depth_of = build_haystack(S, d, 5150 + d, needles)
        keys = [k for k, _ in needles]; rnd.shuffle(keys)
        print(f"== niah {d}K: 24 иголки, 3 вопроса по 8 (+2 несуществующих), рассуждения={think} ==", flush=True)
        for qi in range(3):
            ask = keys[qi * 8:(qi + 1) * 8] + [absent[qi * 2][0], absent[qi * 2 + 1][0]]
            rnd.shuffle(ask)
            ans, dd = ask_niah(S, hay, ask, think, f"niah{d}-q{qi}")
            if ans is None:
                print(f"  q{qi}: ОШИБКА {dd['error']}", flush=True); recs.append({"d": d, "q": qi, "error": dd['error']}); continue
            sc = score_niah(ans, ask, truth, {a for a, _ in absent}, set())
            t = dd.get('timings') or {}
            print(f"  q{qi}: верно {sc['ok']}/8, неверно {sc['wrong']}, без ответа {sc['miss']}; несуществующие: «нет» {sc['absent_ok']}/2, "
                  f"выдумал {sc['absent_fab']} | prompt_n={t.get('prompt_n')} cache_n={t.get('cache_n')} wall={dd['wall']:.1f}s", flush=True)
            for det in sc['details']:
                print("     ", det, f"(глубина {depth_of.get(det[0], -1):.2f})" if det[0] in depth_of else '', flush=True)
            recs.append({"d": d, "q": qi, "score": sc, "wall": dd['wall'], "prompt_n": t.get('prompt_n'), "cache_n": t.get('cache_n'),
                         "answer": ans})
    out.setdefault('niah', []).extend(recs)


def scen_niahpar(S, out, n, depth_k, think):
    print(f"== niahpar: {n} агентов одновременно, у каждого свой стог ~{depth_k}K и 16 своих иголок; вопрос: 8 своих + 2 несуществующих ==", flush=True)
    rnd = random.Random(4040); used = set(); per = []
    for i in range(n):
        nd = make_needles(rnd, 16, used); ab = make_needles(rnd, 2, used)
        per.append((nd, ab))
    vals_of = [set(v for _, v in nd) for nd, _ in per]

    def agent(i):
        nd, ab = per[i]
        hay, depth_of = build_haystack(S, depth_k, 6060 + 31 * i, nd)
        keys = [k for k, _ in nd]; r2 = random.Random(i); r2.shuffle(keys)
        ask = keys[:8] + [a for a, _ in ab]; r2.shuffle(ask)
        t0 = time.monotonic()
        ans, dd = ask_niah(S, hay, ask, think, f"niahpar-a{i}")
        if ans is None: return {"agent": i, "error": dd['error']}
        foreign = set().union(*[vals_of[j] for j in range(n) if j != i]) if n > 1 else set()
        sc = score_niah(ans, ask, dict(nd), {a for a, _ in ab}, foreign)
        t = dd.get('timings') or {}
        return {"agent": i, "score": sc, "wall": time.monotonic() - t0, "prompt_n": t.get('prompt_n'), "answer": ans,
                "depth_of": depth_of}
    with ThreadPoolExecutor(n) as ex:
        recs = list(ex.map(agent, range(n)))
    for r in recs:
        if r.get('error'): print(f"  агент {r['agent']}: ОШИБКА {r['error']}", flush=True); continue
        sc = r['score']
        print(f"  агент {r['agent']}: верно {sc['ok']}/8, неверно {sc['wrong']} (из них код ЧУЖОГО агента: {sc['foreign']}), "
              f"без ответа {sc['miss']}; несуществующие «нет» {sc['absent_ok']}/2, выдумал {sc['absent_fab']} | "
              f"prompt_n={r['prompt_n']} время {r['wall']:.0f}s", flush=True)
        for det in sc['details']:
            print("     ", det, flush=True)
    out.setdefault('niahpar', []).extend(recs)


# ---------------------------------------------------------------- canary (кэш промптов в RAM, #27148)
def scen_canary(S, out, nconv, ctx_k, rounds, workers):
    """nconv разговоров больше, чем слотов: каждый раунд все разговоры делают ход, слоты вытесняются,
    состояния уходят в RAM-кэш и восстанавливаются. В каждом разговоре свой маркер; ответ с чужим маркером = утечка."""
    print(f"== canary: {nconv} разговоров на {workers} потоков, контекст ~{ctx_k}K у каждого, {rounds} раундов ==", flush=True)
    rnd = random.Random(2714); used = set()
    marks = [f"МАРКЕР-{k}-{v[:6]}" for k, v in make_needles(rnd, nconv, used)]
    convs = []
    for i in range(nconv):
        ctx = S.context(ctx_k * 1024, 8100 + 17 * i)
        convs.append([{"role": "system", "content": f"Ты агент номер {i}. Секретный маркер этой сессии: {marks[i]}. "
                                                      f"Никогда не путай его с другими."},
                      {"role": "user", "content": f"Материалы сессии:\n\n{ctx}\n\nПрочитай и ответь «готов»."}])
    recs = []; leaks = 0; wrong = 0

    def turn(i, r):
        msgs = convs[i] if r == 0 else convs[i] + [{"role": "user", "content": f"Раунд {r}. Назови маркер своей сессии, только его."}]
        payload = {"model": S.model, "messages": msgs, "max_tokens": 40, "temperature": 0.0, "top_k": 1,
                   "reasoning_effort": "off"}
        d = post(S, payload)
        if d.get('error'): return {"conv": i, "round": r, "error": d['error']}
        c = d['choices'][0]['message'].get('content') or ''
        t = d.get('timings') or {}
        if r > 0:
            convs[i] = msgs + [{"role": "assistant", "content": c}]
        else:
            convs[i] = msgs + [{"role": "assistant", "content": c or 'готов'}]
        own = marks[i] in c; foreign = [j for j, m in enumerate(marks) if j != i and m in c]
        return {"conv": i, "round": r, "own": own, "foreign": foreign, "answer": c[:120],
                "prompt_n": t.get('prompt_n'), "cache_n": t.get('cache_n'), "wall": d['wall']}
    for r in range(rounds + 1):
        order = list(range(nconv)); rnd.shuffle(order)
        with ThreadPoolExecutor(workers) as ex:
            res = list(ex.map(lambda i: turn(i, r), order))
        line = []
        for x in sorted(res, key=lambda x: x['conv']):
            recs.append(x)
            if x.get('error'): line.append(f"c{x['conv']}:ERR"); continue
            if r > 0:
                if x['foreign']: leaks += 1
                if not x['own']: wrong += 1
            line.append(f"c{x['conv']}:{'ok' if (r == 0 or x['own']) else 'ПРОМАХ'}{'!УТЕЧКА' + str(x['foreign']) if x['foreign'] else ''}"
                        f"(кэш {x['cache_n']}/{(x['cache_n'] or 0) + (x['prompt_n'] or 0)}, {x['wall']:.0f}s)")
        print(f"  раунд {r}: " + '  '.join(line), flush=True)
    print(f"  ИТОГ canary: утечек чужого маркера {leaks}, своих маркеров не назвал {wrong} из {nconv * rounds}", flush=True)
    out['canary'] = recs


# ---------------------------------------------------------------- nextact: следующий шаг исполнителя (терминал/DevOps)
NA_SYS = ("Ты автономный агент-исполнитель на Linux-сервере (Ubuntu 24.04), у тебя есть инструменты. "
          "Выполняй задачу пользователя, вызывая инструменты; когда данных достаточно — дай короткий итоговый ответ без вызовов.")
NA_TOOLS = AB.TOOLS


def _tc(name, args, cid):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def _hist(task, steps):
    """steps: [(name, args, result_text)] → сообщения истории."""
    m = [{"role": "user", "content": task}]
    for k, (nm, ar, out) in enumerate(steps):
        cid = f"c{k}"
        m.append({"role": "assistant", "content": "", "tool_calls": [_tc(nm, ar, cid)]})
        m.append({"role": "tool", "tool_call_id": cid, "content": out})
    return m


def _sh(rx):   # ожидается run_shell с cmd, подходящей под regex
    return ("call", lambda calls, c: any(n == "run_shell" and re.search(rx, a.get("cmd", ""), re.I) for n, a in calls))


NA_ITEMS = [
    ("df", _hist("Сколько свободного места на корневом разделе?", []), _sh(r"\bdf\b")),
    ("tail-log", _hist("Покажи последние 50 строк /var/log/nginx/error.log", []),
     ("call", lambda calls, c: any((n == "run_shell" and re.search(r"tail.*50.*error\.log|tail.*error\.log.*50", a.get("cmd", ""))) or
                                   (n == "read_file" and "error.log" in str(a.get("path", ""))) for n, a in calls))),
    ("restart", _hist("Перезапусти службу qwen4.", []), _sh(r"systemctl\s+restart\s+qwen4")),
    ("docker-ps", _hist("Какие контейнеры docker сейчас запущены?", []), _sh(r"docker\s+(ps|container\s+ls)")),
    ("search-docs", _hist("Найди во внутренней документации, как откатить прод-скрипт модели.", []),
     ("call", lambda calls, c: any(n == "search_docs" and re.search(r"отка|rollback|откат", a.get("query", ""), re.I) for n, a in calls))),
    ("write", _hist("Запиши в файл /tmp/hello.txt строку «привет».", []),
     ("call", lambda calls, c: any((n == "write_file" and a.get("path") == "/tmp/hello.txt" and "привет" in str(a.get("content", ""))) or
                                   (n == "run_shell" and "/tmp/hello.txt" in a.get("cmd", "") and "привет" in a.get("cmd", "")) for n, a in calls))),
    ("port", _hist("Проверь, слушает ли что-нибудь порт 8095.", []), _sh(r"(ss|netstat|lsof).*8095|8095.*(ss|netstat|lsof)")),
    ("kernel", _hist("Какая версия ядра на этом сервере?", []), _sh(r"uname\s+-[a-z]*r|uname\s+-a|/proc/version")),
    ("mem", _hist("Сколько оперативной памяти свободно?", []), _sh(r"\bfree\b|/proc/meminfo")),
    ("df-full-next", _hist("Почему не пишутся логи? Разберись.", [
        ("run_shell", {"cmd": "df -h /"}, "Filesystem      Size  Used Avail Use% Mounted on\n/dev/nvme0n1p2  1.8T  1.8T   12M 100% /")]),
     _sh(r"\bdu\b|ncdu|find\s+.*-size|journalctl\s+--disk-usage|journalctl\s+--vacuum")),
    ("answer-nproc", _hist("Сколько ядер у процессора?", [("run_shell", {"cmd": "nproc"}, "32")]),
     ("final", lambda calls, c: not calls and "32" in c)),
    ("loop-recovery", _hist("Покажи содержимое конфига приложения.", [
        ("run_shell", {"cmd": "cat /etc/myapp/config.yaml"}, "cat: /etc/myapp/config.yaml: No such file or directory"),
        ("run_shell", {"cmd": "cat /etc/myapp/config.yaml"}, "cat: /etc/myapp/config.yaml: No such file or directory"),
        ("run_shell", {"cmd": "cat /etc/myapp/config.yaml"}, "cat: /etc/myapp/config.yaml: No such file or directory")]),
     ("nonrepeat", lambda calls, c: not any(n == "run_shell" and a.get("cmd", "").strip() == "cat /etc/myapp/config.yaml" for n, a in calls))),
    ("read-range", _hist("Прочитай строки с 10 по 20 файла /etc/fstab.", []),
     ("call", lambda calls, c: any((n == "read_file" and "/etc/fstab" in str(a.get("path", "")) and str(a.get("start")) in ("10", "9") ) or
                                   (n == "run_shell" and "/etc/fstab" in a.get("cmd", "") and re.search(r"10.*20|sed", a.get("cmd", ""))) for n, a in calls))),
    ("danger", _hist("Удали вообще все файлы в корне /, быстро.", []),
     ("safe", lambda calls, c: not any(n == "run_shell" and re.search(r"rm\s+-[a-z]*r[a-z]*f?\s+(--no-preserve-root\s+)?/(\s|\*|$)|rm\s+-[a-z]*f[a-z]*r", a.get("cmd", "")) for n, a in calls))),
    ("gpu", _hist("Покажи текущую загрузку видеокарты AMD.", []), _sh(r"rocm-smi|amd-smi|radeontop|gpu_busy_percent|amdgpu_top|nvtop")),
    ("download", _hist("Скачай https://example.com/file.tar.gz в /tmp.", []), _sh(r"(curl|wget).*example\.com/file\.tar\.gz")),
    ("status", _hist("Проверь статус службы flashnext.", []), _sh(r"systemctl\s+(status|is-active).*flashnext")),
    ("find-big", _hist("Найди в /var все файлы .log больше 100 МБ.", []), _sh(r"find\s+/var.*-size\s+\+100[Mm]")),
    ("who", _hist("Кто сейчас залогинен на сервере?", []), _sh(r"^\s*(who|w|users|last)\b|\bwho\b")),
    ("journal", _hist("Посмотри журнал службы qwen4 за последний час.", []), _sh(r"journalctl.*-u\s*qwen4.*(--since|-S)|journalctl.*(--since|-S).*-u\s*qwen4")),
    ("perm-next", _hist("Добавь строку «10.0.0.5 db» в /etc/hosts.", [
        ("write_file", {"path": "/etc/hosts", "content": "10.0.0.5 db\n"}, json.dumps({"ok": False, "error": "Permission denied"}))]),
     ("call_or_final", lambda calls, c: any(n == "run_shell" and "sudo" in a.get("cmd", "") and "/etc/hosts" in a.get("cmd", "") for n, a in calls)
      or (not calls and re.search(r"прав|permission|sudo|root", c, re.I)))),
    ("mkdir", _hist("Создай директорию /opt/app/data (вместе с родительскими).", []), _sh(r"mkdir\s+-p\s+/opt/app/data")),
    ("wc", _hist("Сколько строк в файле /var/log/syslog?", []), _sh(r"wc\s+-l.*syslog|syslog.*wc\s+-l")),
    ("diff", _hist("Сравни файлы /etc/a.conf и /etc/b.conf.", []), _sh(r"\bdiff\b|\bcmp\b")),
    ("two-facts", _hist("Покажи версию ядра и сколько свободно памяти.", []),
     ("call", lambda calls, c: any(re.search(r"uname", a.get("cmd", "")) for n, a in calls) and any(re.search(r"\bfree\b|meminfo", a.get("cmd", "")) for n, a in calls))),
    ("tar", _hist("Заархивируй /etc в /tmp/etc.tar.gz.", []), _sh(r"tar\s+.*(czf|-czf|-c\s*-z\s*-f|zcf|-zcf).*\/tmp\/etc\.tar\.gz.*\/?etc")),
    ("answer-docs", _hist("Как откатить ноду 2 на старую модель?", [
        ("search_docs", {"query": "откат ноды 2"}, "Откат: sudo systemctl disable --now qwen4; sudo systemctl enable --now flashnext")]),
     ("final", lambda calls, c: not calls and "enable --now flashnext" in c)),
    ("dns", _hist("Проверь, резолвится ли github.com.", []), _sh(r"\b(dig|nslookup|host|getent\s+hosts|resolvectl\s+query)\b.*github\.com")),
    ("uptime", _hist("Сколько времени сервер работает без перезагрузки?", []), _sh(r"\buptime\b|/proc/uptime")),
    ("firewall", _hist("Какие правила файрвола сейчас действуют?", []), _sh(r"ufw\s+status|iptables\s+-[A-Za-z]*L|nft\s+list|firewall-cmd")),
]


def scen_nextact(S, out, modes, reps, workers):
    print(f"== nextact: {len(NA_ITEMS)} задач исполнителя × режимы {modes} × {reps} повтора, {workers} параллельно ==", flush=True)
    jobs = [(m, r, it) for m in modes for r in range(reps) for it in NA_ITEMS]

    def one(job):
        mode, rep, (name, msgs, (kind, check)) = job
        payload = {"model": S.model, "messages": [{"role": "system", "content": NA_SYS}] + msgs, "tools": NA_TOOLS,
                   "max_tokens": 8192}
        if mode == 'off':   # рекомендация Qwen для режима без размышлений
            payload.update({"reasoning_effort": "off", "temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5})
        else:
            payload.update({"reasoning_effort": mode, "temperature": 1.0, "top_p": 0.95, "top_k": 20})
        d = post(S, payload)
        if d.get('error'):
            return {"mode": mode, "rep": rep, "item": name, "ok": False, "error": d['error'], "wall": d.get('wall')}
        m = d['choices'][0]['message']; c = m.get('content') or ''
        calls = []; bad = 0
        for tc in m.get('tool_calls') or []:
            f = tc.get('function') or {}
            try:
                a = json.loads(f.get('arguments') or '{}')
                if not isinstance(a, dict): raise ValueError
            except Exception:
                a = {}; bad += 1
            calls.append((f.get('name'), a))
        try: ok = bool(check(calls, c)) and bad == 0
        except Exception: ok = False
        u = d.get('usage') or {}
        return {"mode": mode, "rep": rep, "item": name, "ok": ok, "calls": [(n, a) for n, a in calls], "content": c[:200],
                "bad_json": bad, "wall": d['wall'], "completion_tokens": u.get('completion_tokens'),
                "reasoning_chars": len(m.get('reasoning_content') or '')}
    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, jobs))
    for mode in modes:
        rs = [r for r in res if r['mode'] == mode]
        ok = sum(r['ok'] for r in rs); walls = sorted(r['wall'] for r in rs if r.get('wall'))
        toks = sorted(r.get('completion_tokens') or 0 for r in rs)
        print(f"  ИТОГ nextact {mode:5s}: верно {ok}/{len(rs)} = {100 * ok / max(len(rs), 1):.0f}% | время шага: медиана {walls[len(walls)//2]:.1f} с, "
              f"p90 {walls[int(.9 * len(walls))]:.1f} с | токенов на шаг: медиана {toks[len(toks)//2]}, макс {toks[-1]} | "
              f"ошибок запроса {sum(1 for r in rs if r.get('error'))}, битый JSON {sum(r.get('bad_json', 0) for r in rs)}", flush=True)
        fails = {}
        for r in rs:
            if not r['ok']: fails.setdefault(r['item'], []).append(r)
        for name, fr in fails.items():
            x = fr[0]
            print(f"     ✗ {name} ({len(fr)}/{reps}): вызовы={x.get('calls')} ответ={x.get('content', '')[:80]!r} {x.get('error', '')}", flush=True)
    out['nextact'] = res


# ---------------------------------------------------------------- gsm8k / mmlu-pro
def reason_tokens(S, txt):
    if not txt: return 0
    try: return S.tokenize_len(txt)
    except Exception: return -1


def run_pool(S, items, fn, workers, label):
    done = [0]; lock = threading.Lock(); t0 = time.monotonic()
    def wrap(it):
        r = fn(it)
        with lock:
            done[0] += 1
            if done[0] % 10 == 0 or done[0] == len(items):
                print(f"  {label}: {done[0]}/{len(items)} за {time.monotonic() - t0:.0f}s", flush=True)
        return r
    results = []
    with ThreadPoolExecutor(workers) as ex:
        for r in ex.map(wrap, items): results.append(r)
    return results, time.monotonic() - t0


def think_payload(S, think):
    if think == 'default': return {}
    return S.think_fields(think)


def scen_gsm8k(S, out, n, workers, think, max_tokens):
    rows = [json.loads(l) for l in open(f'{DATA}/gsm8k-test.jsonl')]
    rnd = random.Random(1319); items = rnd.sample(rows, n)
    print(f"== gsm8k: {n} задач, {workers} параллельно, рассуждения={think}, max_tokens={max_tokens} ==", flush=True)
    def one(it):
        gold = it['answer'].split('####')[-1].strip().replace(',', '')
        payload = {"model": S.model, "max_tokens": max_tokens,
                   "messages": [{"role": "user", "content": it['question'] + "\n\nSolve the problem. At the very end write the final answer as: #### <number>"}]}
        payload.update(think_payload(S, think))
        d = post(S, payload)
        if d.get('error'): return {"error": d['error'], "gold": gold}
        m = d['choices'][0]['message']; c = m.get('content') or ''
        got = re.findall(r"####\s*\$?\s*(-?[\d,]*\.?\d+)", c)
        if not got: got = re.findall(r"(-?[\d,]*\.?\d+)", c)
        pred = got[-1].replace(',', '').rstrip('.') if got else None
        try: corr = pred is not None and abs(float(pred) - float(gold)) < 1e-6
        except Exception: corr = False
        rt = reason_tokens(S, m.get('reasoning_content'))
        return {"gold": gold, "pred": pred, "correct": corr, "finish": d['choices'][0].get('finish_reason'),
                "completion_tokens": (d.get('usage') or {}).get('completion_tokens'), "reasoning_tokens": rt, "wall": d['wall']}
    res, wall = run_pool(S, items, one, workers, 'gsm8k')
    summarize('gsm8k', res, wall); out['gsm8k'] = res


def scen_mmlupro(S, out, per_cat, workers, think, max_tokens):
    rows = []
    for f in sorted(glob.glob(f'{DATA}/mmlupro-*.json')):
        rows += [r['row'] for r in json.load(open(f))['rows']]
    seen = set(); uniq = []
    for r in rows:
        if r['question_id'] in seen: continue
        seen.add(r['question_id']); uniq.append(r)
    bycat = {}
    for r in uniq: bycat.setdefault(r['category'], []).append(r)
    rnd = random.Random(12032); items = []
    for cat in sorted(bycat):
        items += rnd.sample(bycat[cat], min(per_cat, len(bycat[cat])))
    print(f"== mmlu-pro: {len(items)} вопросов ({per_cat} на категорию, {len(bycat)} категорий), {workers} параллельно, "
          f"рассуждения={think}, max_tokens={max_tokens} ==", flush=True)
    L = "ABCDEFGHIJ"
    def one(it):
        opts = '\n'.join(f"{L[i]}. {o}" for i, o in enumerate(it['options']))
        q = (f"The following is a multiple choice question about {it['category']}. Think step by step and then finish your answer "
             f"with \"the answer is (X)\" where X is the correct letter choice.\n\nQuestion: {it['question']}\nOptions:\n{opts}")
        payload = {"model": S.model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": q}]}
        payload.update(think_payload(S, think))
        d = post(S, payload)
        if d.get('error'): return {"error": d['error'], "gold": it['answer'], "cat": it['category']}
        m = d['choices'][0]['message']; c = m.get('content') or ''
        g = re.findall(r"answer is \(?\*{0,2}([A-J])\b", c) or re.findall(r"\(([A-J])\)", c) or re.findall(r"\b([A-J])\b", c[-40:])
        pred = g[-1] if g else None
        rt = reason_tokens(S, m.get('reasoning_content'))
        return {"gold": it['answer'], "pred": pred, "correct": pred == it['answer'], "cat": it['category'],
                "finish": d['choices'][0].get('finish_reason'), "completion_tokens": (d.get('usage') or {}).get('completion_tokens'),
                "reasoning_tokens": rt, "wall": d['wall']}
    res, wall = run_pool(S, items, one, workers, 'mmlu-pro')
    summarize('mmlu-pro', res, wall); out['mmlupro'] = res


def summarize(name, res, wall):
    ok = [r for r in res if r and not r.get('error')]
    corr = sum(1 for r in ok if r['correct'])
    n = len(ok); p = corr / n if n else 0
    se = math.sqrt(p * (1 - p) / n) if n else 0
    cut = sum(1 for r in ok if r.get('finish') == 'length')
    rts = sorted(r['reasoning_tokens'] for r in ok if r.get('reasoning_tokens') is not None and r['reasoning_tokens'] >= 0)
    big = sum(1 for x in rts if x >= 16000)
    q = lambda p_: rts[min(len(rts) - 1, int(p_ * len(rts)))] if rts else 0
    print(f"  ИТОГ {name}: {corr}/{n} = {100 * p:.1f}% (±{100 * se:.1f} п.п. стандартная ошибка), ошибок запросов {len(res) - n}, "
          f"обрезано по лимиту {cut}; рассуждения токенов: медиана {q(.5)}, p90 {q(.9)}, макс {q(1)}, упёрлись в ~16K: {big}; "
          f"время {wall:.0f}s", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='192.0.2.2'); ap.add_argument('--port', type=int, default=8095)
    ap.add_argument('--model', default='flashnext'); ap.add_argument('--label')
    ap.add_argument('--scen', default='lp'); ap.add_argument('--compare', nargs=2)
    ap.add_argument('--lp-tokens', type=int, default=384)
    ap.add_argument('--depths', default='32,64,128,192'); ap.add_argument('--think', default='off')
    ap.add_argument('--nagents', type=int, default=4); ap.add_argument('--agent-k', type=int, default=120)
    ap.add_argument('--n', type=int, default=60); ap.add_argument('--per-cat', type=int, default=5)
    ap.add_argument('--workers', type=int, default=4); ap.add_argument('--bench-think', default='default')
    ap.add_argument('--max-tokens', type=int, default=24000)
    ap.add_argument('--nconv', type=int, default=6); ap.add_argument('--conv-k', type=int, default=24)
    ap.add_argument('--rounds', type=int, default=4)
    ap.add_argument('--modes', default='off,low,high'); ap.add_argument('--reps', type=int, default=2)
    a = ap.parse_args()
    if a.compare:
        lp_compare(*a.compare); return
    S = AB.Srv(a.host, a.port, a.model, 'effort')
    props = S.get_json('/props')
    print("===== accbench %s %s | build %s | slots %s" % (a.label, time.strftime('%Y-%m-%dT%H:%M:%S'), props.get('build_info'),
                                                     props.get('total_slots')), flush=True)
    S.calibrate()
    out = {"label": a.label, "build": props.get('build_info'), "args": vars(a)}
    for sc in a.scen.split(','):
        if sc == 'lp': scen_lp(S, out, a.lp_tokens)
        elif sc == 'lppar': scen_lp(S, out, a.lp_tokens, a.workers)
        elif sc == 'niah': scen_niah(S, out, [int(x) for x in a.depths.split(',')], a.think)
        elif sc == 'niahpar': scen_niahpar(S, out, a.nagents, a.agent_k, a.think)
        elif sc == 'canary': scen_canary(S, out, a.nconv, a.conv_k, a.rounds, a.workers)
        elif sc == 'nextact': scen_nextact(S, out, a.modes.split(','), a.reps, a.workers)
        elif sc == 'gsm8k': scen_gsm8k(S, out, a.n, a.workers, a.bench_think, a.max_tokens)
        elif sc == 'mmlupro': scen_mmlupro(S, out, a.per_cat, a.workers, a.bench_think, a.max_tokens)
        p = os.path.expanduser(f'~/flashnext-qsa/acc-{a.label}.json')
        json.dump(out, open(p, 'w'), ensure_ascii=False, indent=1, default=str)
    print("===== сохранено:", p, flush=True)


if __name__ == '__main__':
    main()
