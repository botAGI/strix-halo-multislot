#!/usr/bin/env python3
"""Redaction of the raw bench archive before publication. Standard library only.

    redact.py <unpacked archive dir> <private map .json> <output dir>

The private map is NOT published. It lists the literal strings of the private network
(host names, user names, addresses) and what each one becomes:

    {"text": [["<private string>", "<public replacement>"], ...],   # applied in this order
     "forbidden": ["<substring that must not survive>", ...]}

What the script does, in this order:
1. copies only the files on the allow-list below (everything else stays private);
2. applies the text replacements to every copied file;
3. in the token-level dumps (results/acc-lp*.json) replaces the tokens of the long-context
   prompts with position-local pseudonyms (see pseudonymize_lp) and writes them as .json.gz;
4. cleans the working journal (drops infrastructure details, marks unpublished files);
5. checks that no forbidden substring is left, and prints the counts for REDACTION.md.
"""
import collections
import gzip
import json
import re
import sys
from pathlib import Path

SRC, MAP, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
PRIVATE = json.loads(MAP.read_text(encoding="utf-8"))

# ---------------------------------------------------------------- 1. what is published
HARNESS = ["agentbench.py", "accbench.py", "soak.py", "ramp.py", "ramp.py.node2-run"]
RUNNERS = ["acc-run.sh", "agent-run.sh", "bench-run.sh", "deep-run.sh", "kv-run.sh", "mem-run.sh", "mtp-par.sh",
           "mtp-probe.sh", "rest-run.sh", "tune-run.sh", "xhigh-run.sh", "postreboot-ab.sh"]
CONFIG = ["qwen4-vk.sh", "qwen4.service"]
LOG_PREFIX = ["acc-run-", "agent-run-", "bench-run-", "deep-run-", "kv-run-", "mem-run-", "mtp-par-", "mtp-probe-",
              "rest-run-", "tune-run-", "xhigh-run-", "postreboot-ab-", "postreboot-run-", "ramp-dry-", "ramp30-",
              "soak2-", "soak3-", "soak4-"]
JSON_PREFIX = ["agentbench-", "acc-", "soak-final4", "ramp-ramp"]


def published(rel: Path) -> bool:
    top, name = rel.parts[0], rel.name
    if top == "README.md":
        return True
    if top == "scripts":
        return name in HARNESS or name in RUNNERS
    if top == "node2-config":
        return name in CONFIG
    if top == "results":
        if name.endswith(".json"):
            return any(name.startswith(p) for p in JSON_PREFIX)
        if name.endswith(".log"):
            return any(name.startswith(p) for p in LOG_PREFIX)
    return False


files = sorted(p for p in SRC.rglob("*") if p.is_file() and "__MACOSX" not in p.parts)
keep = [p for p in files if published(p.relative_to(SRC))]
drop = [p for p in files if p not in keep]

# ---------------------------------------------------------------- 2. text replacements
counts = collections.Counter()


def replace(text: str) -> str:
    for old, new in PRIVATE["text"]:
        n = text.count(old)
        if n:
            counts[new] += n
            text = text.replace(old, new)
    return text


# ---------------------------------------------------------------- 3. token-level dumps
def pseudonymize_lp(paths):
    """The 6 long-context prompts (kind ctx8K/ctx16K/ctx32K) are built from private documentation, and the
    generated tokens quote it. For those prompts every token (the chosen one and its top-5 alternatives) is
    replaced by a pseudonym "§n". The numbering is local to one position of one prompt and shared by all dumps,
    so "same token at the same position in two runs" survives, and nothing links one position to another.
    Token ids are removed for these prompts; logprobs, counts and timings are untouched.
    accbench.lp_compare gives the same result on the redacted dumps as on the raw ones."""
    data = {p: json.loads(replace(p.read_text(encoding="utf-8"))) for p in paths}
    classes = collections.defaultdict(dict)
    key = lambda t, i: i if i is not None else t
    for p in sorted(data):
        for r in data[p]["lp"]:
            if r.get("error") or not str(r.get("kind", "")).startswith("ctx"):
                continue
            for j, tok in enumerate(r["toks"]):
                c = classes[(r["i"], j)]
                c.setdefault(key(tok["t"], tok.get("id")), len(c))
                for t, i, _ in tok["top"]:
                    c.setdefault(key(t, i), len(c))
    hidden = 0
    for p in sorted(data):
        for r in data[p]["lp"]:
            if r.get("error") or not str(r.get("kind", "")).startswith("ctx"):
                continue
            for j, tok in enumerate(r["toks"]):
                c = classes[(r["i"], j)]
                tok["top"] = [[f"§{c[key(t, i)]}", None, lp] for t, i, lp in tok["top"]]
                tok["t"], tok["id"] = f"§{c[key(tok['t'], tok.get('id'))]}", None
                hidden += 1
            r["redacted"] = "tokens replaced by position-local pseudonyms, see REDACTION.md"
    return data, hidden


# ---------------------------------------------------------------- 4. the working journal
def clean_journal(text: str) -> str:
    lines = text.split("\n")
    out, skip_block = [], False
    for line in lines:
        if line.startswith("Папка не коммитится"):
            out.append("")
            out.append("> Журнал опубликован в том виде, в каком вёлся в день замеров. Что убрано и заменено перед публикацией, "
                       "записано в `REDACTION.md`. Дампы `results/acc-lp*.json` лежат сжатыми: `results/acc-lp*.json.gz`.")
            continue
        if "Контрольные суммы — в `scripts/SHA256SUMS`" in line:
            line = line.replace("Контрольные суммы — в `scripts/SHA256SUMS`", "Контрольные суммы всего набора — в `SHA256SUMS` в корне")
        if line.startswith("- бэкап прежнего юнита:"):
            out.append("- прежний юнит сохранён в бэкапе;")
            continue
        if line.startswith("**Бэкап:**"):
            out.append("**Бэкап** прежней конфигурации мастера сделан перед переносом.")
            continue
        if line.startswith("**Снимок эндпоинтов до перезагрузки**"):
            skip_block = True  # список адресов, портов и служб мастера: наружу не идёт
            continue
        if skip_block:
            if line.startswith("- "):
                continue
            skip_block = False
            if not line.strip():
                continue
        if line.startswith("| Эндпоинты |"):
            continue
        if "на мастере ещё Grafana, Prometheus, VS Code" in line:
            line = line.replace("на мастере ещё Grafana, Prometheus, VS Code", "на мастере работают ещё служебные процессы")
        if line.startswith("- В конфигах есть LAN-адреса и пути"):
            line = ("- Адреса, имена машин и домашние пути в скриптах, конфигах и логах заменены условными; "
                    "служебные файлы стенда не опубликованы. Что именно, записано в `REDACTION.md`.")
        if line.startswith("- Корпус для длинного контекста — внутренняя документация."):
            line = ("- Корпус для длинного контекста — внутренняя документация, он не опубликован. В дампах "
                    "`results/acc-lp*.json` токены шести длинных заданий заменены псевдонимами (см. `REDACTION.md`): "
                    "сравнение прогонов токен в токен воспроизводится, текст ответов нет.")
        out.append(line)
    text = "\n".join(out)
    # ссылки на файлы, которые в открытый набор не вошли
    dropped = {str(p.relative_to(SRC)) for p in drop}
    stems = sorted({d.rsplit("-20261210", 1)[0] for d in dropped if d.startswith("results/")} | dropped, key=len, reverse=True)

    def mark(m):
        ref = m.group(1)
        base = ref.split(" ")[0]
        gone = base in dropped or any(base.rstrip("*") and s.startswith(base.rstrip("*")) for s in dropped if "*" in base)
        return f"`{ref}` (не опубликовано)" if gone else m.group(0)

    text = re.sub(r"`((?:scripts|results|node2-config)/[^`]+)`(?! \(не опубликовано\))", mark, text)
    text = re.sub(r"\[((?:scripts|results|node2-config)/[^\]]+)\]\(([^)]+)\)", lambda m: m.group(0), text)
    return text


# ---------------------------------------------------------------- run
OUT.mkdir(parents=True, exist_ok=True)
lp_paths = [p for p in keep if p.parent.name == "results" and p.name.startswith("acc-lp") and p.suffix == ".json"]
lp_data, hidden = pseudonymize_lp(lp_paths)
written = []
for p in keep:
    rel = p.relative_to(SRC)
    dst = OUT / ("JOURNAL.ru.md" if str(rel) == "README.md" else rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if p in lp_data:
        # дампы по токенам тяжёлые: пишем плотно и сжимаем, время в заголовке gzip нулевое, чтобы файл был повторяем
        dst = dst.with_name(dst.name + ".gz")
        with open(dst, "wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0) as z:
            z.write((json.dumps(lp_data[p], ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        written.append(dst)
        continue
    else:
        body = replace(p.read_text(encoding="utf-8"))
        if str(rel) == "README.md":
            body = clean_journal(body)
    dst.write_text(body, encoding="utf-8")
    if p.suffix in (".sh", ".py") or p.name.endswith(".node2-run"):
        dst.chmod(0o755 if p.suffix == ".sh" else 0o644)
    written.append(dst)

# ---------------------------------------------------------------- 5. checks
bad = collections.Counter()
for dst in written:
    t = gzip.open(dst, "rt", encoding="utf-8").read() if dst.suffix == ".gz" else dst.read_text(encoding="utf-8")
    for s in PRIVATE["forbidden"]:
        if s in t:
            bad[f"{dst.relative_to(OUT)}: {len(s)}-char forbidden string"] += t.count(s)
kinds = collections.Counter(str(p.relative_to(SRC).parts[0]) for p in drop)
print(f"published {len(written)} files, withheld {len(drop)} ({dict(kinds)})")
print(f"replacements: {sum(counts.values())} in total, by replacement: {dict(counts)}")
print(f"token dumps: {len(lp_paths)} files, {hidden} token positions pseudonymized")
print("forbidden strings left:", dict(bad) if bad else "none")
sys.exit(1 if bad else 0)
