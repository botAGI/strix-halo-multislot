# What was removed or replaced before publication

The measurements ran on machines of a private network, and the long-context tests read
private documentation. The raw archive of the day therefore could not be published as it
was. Everything below was done by `redact.py`; nothing was edited by hand in the data files.

## Withheld files

Of 150 files in the archive 118 are published and 32 are withheld. None of the withheld files
holds a measurement that the journal quotes from a table.

| What | Why |
|---|---|
| Security and network audit logs of the two machines, and the scripts that made them | They describe how the hosts are protected. Not part of the measurement |
| Lists of running services and system snapshots taken before and after the reboots | Inventory of the hosts |
| Provisioning logs and scripts of the second machine, the snapshot of its endpoints | Addresses, ports and services of the network |
| One-off maintenance scripts and the log of installing the final unit | They change the hosts; the final unit itself is published in `node2-config/` |
| The original checksum list of the scripts | Replaced by `SHA256SUMS` for the published set |

The journal still mentions these files where it tells how a step was done. Each mention is
marked «(не опубликовано)».

## Replaced strings

150 replacements in the published files:

| Was | Became |
|---|---|
| Host names of the two machines | `node2`, `master` |
| User names and home directories | `user`, `/home/user` |
| Addresses of the machines on the local network and on the direct link | `192.0.2.x`, the range reserved for documentation (RFC 5737) |

The address `10.0.0.5` was left as it is: it belongs to the synthetic task set `nextact` in
`scripts/accbench.py`, not to a real host.

## Token-level dumps

`results/acc-lp*.json.gz`, 15 files. Each holds 24 greedy generations with top-5 logprobs.

- 18 short prompts are public text and are published in full: tokens, ids, logprobs.
- 6 long-context prompts (`ctx8K`, `ctx16K`, `ctx32K`, two of each) are built from the private
  corpus, and the generated tokens quote it. For these prompts every token, the chosen one and
  its top-5 alternatives, is replaced by a pseudonym `§n`, and the token id is removed. 34,397
  token positions in total.
- The numbering is local to one position of one prompt and is shared by all 15 dumps. So the
  fact "the same token at the same position in two runs" survives, and nothing links one
  position to another: the text cannot be put back together.
- Logprobs, token counts, timings and draft acceptance are untouched.

The dumps were also rewritten without indentation and compressed with gzip. Unpack them
before running `scripts/accbench.py --compare`; `verify_lp.py` reads them as they are.

## Edits in the journal

`JOURNAL.ru.md` is the working journal of the day with these edits:

- the note that the folder is a draft for an article is replaced by a publication note;
- two paths of backups are replaced by a plain sentence;
- the list of the second machine's endpoints and the table row about it are removed;
- the names of monitoring programs on the second machine are replaced by "service processes";
- two caveats about cleaning the data before publication now say what was done;
- the reference to the checksum list points to `SHA256SUMS`.

No number, table or finding of the journal was changed.

## How it was checked

1. `redact.py` fails if any string from its private list survives in a published file. It
   reports none.
2. A separate scan of the published set found no private-range address except `10.0.0.5`, no
   public address, no UUID, no MAC address, no key, no e-mail address.
3. All six-word fragments of the withheld answers were searched for in the published set. The
   only matches are generic shell lines that the scripts also contain, such as a `curl` call
   to `/v1/chat/completions`.
4. `verify_lp.py` was run on the raw dumps and on the redacted ones. The output is identical
   line for line, and it matches the journal: 22/24 identical answers and mean KL 0.00003 for
   the noise floor, 18/24 for Mesa 26.3.2 against 25.2.8, 24/24 for every fresh-start pair.
