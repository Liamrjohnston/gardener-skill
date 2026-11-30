#!/usr/bin/env python3
"""Gardener, weekly pass. Free: no model, no network. Normally started by `gardener.py FOLDER --weekly`.

What it does by itself (each one backed up first, skipped if the file was edited in the last hour):
  - rebuilds an index file (default INDEX.md) so Claude finds the current version first
  - rolls long rule files (decisions.md, preferences.md): the oldest entries move, word for word,
    to the head of a `## Details` section. They stay live; nothing is dropped.
What it only proposes (a move or an archive happens only after `--record-yes PATH`):
  - entries that look replaced but still sit above the `## Superseded` line
  - two live entries answering the same question
  - idle projects: keep or archive
  - stray media (pictures, audio, video) inside the notes folder
  - skills not used in 60 days (read from Claude Code's own session logs)
  - a folder holding more than 15 skills
It never deletes anything and never touches anything outside the folder.
"""
import collections
import datetime as dt
import json
import os
import re
import shutil
import sys
import time
import urllib.parse

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener as G  # noqa: E402

MEDIA_EXT = {
    "picture": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp", ".tif", ".tiff", ".svg"},
    "audio": {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".aiff", ".aif"},
    "video": {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"},
}
INDEX_MARK = "<!-- gardener-index: rebuilt by Gardener every week; edits are overwritten -->"
ENTRY = re.compile(r"^[-*+]\s+\S")
SUPERSEDED = re.compile(r"^##\s+Superseded\b", re.I)
DETAILS = re.compile(r"^##\s+Details\b", re.I)
DETAILS_INTRO = "Older entries, moved here word for word to keep the top short. They are still live and apply exactly as before."
REPLACED = re.compile(r"~~|\bsuperseded\b|\breplaced (by|with|on)\b|\bno longer (true|applies|valid|used)\b|\bobsolete\b|\bdeprecated\b", re.I)
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DATE_LEAD = re.compile(
    r"^[\s*_\[(]*(?:(\d{4})-(\d{2})-(\d{2})|(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?,?\s+(\d{4})|([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4}))[\])*_]*\s*[|:\-]*\s*")


def media_kind(rel):
    ext = os.path.splitext(rel)[1].lower()
    for kind, exts in MEDIA_EXT.items():
        if ext in exts:
            return kind
    return None


def posix(p):
    return p.replace(os.sep, "/")


def human_size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "bytes" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def quote_path(rel):
    return urllib.parse.quote(posix(rel), safe="/-_.~")


def unique_report_path(folder, stem):
    path = os.path.join(folder, stem + ".md")
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, "%s-%d.md" % (stem, n))
        n += 1
    return path


def backup_copy(root, rel, stamp):
    dest = os.path.join(root, G.STATE_DIR, "backups", stamp, rel)
    if not G.inside(root, dest):
        raise ValueError("backup would land outside the folder")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copy2(os.path.join(root, rel), dest)
    return os.path.relpath(dest, root)


def write_keep_time(path, text, like):
    """Write text to path (via a temp file) and give it the edit time of `like`, so a fix never looks like a human edit."""
    tmp = path + ".gardener-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    st = os.stat(like)
    os.utime(tmp, (st.st_atime, st.st_mtime))
    os.replace(tmp, path)


def append_log(root, name, line):
    os.makedirs(os.path.join(root, G.STATE_DIR), exist_ok=True)
    with open(os.path.join(root, G.STATE_DIR, name), "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def is_recent(root, rel, cfg, now):
    try:
        return (now - os.path.getmtime(os.path.join(root, rel))) < cfg["recent_minutes"] * 60
    except OSError:
        return False


# ---------------------------------------------------------------- (a) the index

def build_index_text(root, files, texts, cfg):
    name = cfg["index_name"]
    media = cfg["media_folder"]
    skills = G.find_skill_dirs(files)
    older = {}
    for g in G.find_duplicates(root, files, texts):
        current = g["items"][0][0]
        for item, _ in g["items"][1:]:
            older[item] = current

    def keep(rel):
        return (rel != name and not G.in_old_dir(rel) and not rel.startswith(media + os.sep)
                and not any(rel.startswith(d + os.sep) for d in skills if d != "."))

    lines = [INDEX_MARK, "# Index", "",
             "Every skill and note in this folder with its one-line summary. Rebuilt by Gardener each week. "
             "Start here: where an older copy sits next to a newer one, use the newer one.", ""]
    count = 0
    limit = cfg["index_max_entries"]
    if skills:
        lines += ["## Skills", ""]
        for d in sorted(skills):
            if count >= limit:
                break
            text = texts.get(skills[d]) or ""
            label = G.skill_label(d, text)
            note = " (older version, use `%s`)" % os.path.basename(older[d]) if d in older else ""
            lines.append("- **%s**%s ([%s](%s)): %s" % (label, note, posix(skills[d]), quote_path(skills[d]), G.summary_of(text) or "no summary yet"))
            count += 1
        lines.append("")
    groups = collections.OrderedDict()
    for rel in sorted(files):
        if not rel.lower().endswith((".md", ".markdown")) or not keep(rel):
            continue
        top = rel.split(os.sep)[0] if os.sep in rel else "Top level"
        groups.setdefault(top, []).append(rel)
    skipped = 0
    for top in sorted(groups, key=lambda t: (t != "Top level", t.casefold())):
        lines += ["## %s" % ("Notes at the top" if top == "Top level" else top), ""]
        for rel in groups[top]:
            if count >= limit:
                skipped += 1
                continue
            note = " (older version, use `%s`)" % os.path.basename(older[rel]) if rel in older else ""
            lines.append("- [%s](%s)%s: %s" % (posix(rel), quote_path(rel), note, G.summary_of(texts.get(rel) or "") or "no summary yet"))
            count += 1
        lines.append("")
    if skipped:
        lines += ["%d more notes are not listed (index_max_entries is %d)." % (skipped, limit), ""]
    return "\n".join(lines).rstrip("\n") + "\n", count


def do_index(root, files, texts, cfg, dry, no_fix, now, stamp):
    text, count = build_index_text(root, files, texts, cfg)
    rel = cfg["index_name"]
    path = os.path.join(root, rel)
    res = {"name": rel, "entries": count, "status": None}
    if os.path.exists(path):
        old = G.read_text(path)
        if old is None or INDEX_MARK not in old:
            res["status"] = "foreign"
            return res
        if old == text:
            res["status"] = "unchanged"
            return res
        if is_recent(root, rel, cfg, now):
            res["status"] = "recent"
            return res
    if dry or no_fix:
        res["status"] = "would_write"
        return res
    if os.path.exists(path):
        res["backup"] = backup_copy(root, rel, stamp)
    tmp = path + ".gardener-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)
    res["status"] = "written"
    return res


# ---------------------------------------------------------------- (b) roll long rule files

def entry_blocks(lines, start, end):
    """(first, last_exclusive) for each list entry between two line numbers. An entry is a bullet plus its wrapped lines."""
    out, i = [], start
    while i < end:
        if ENTRY.match(lines[i]):
            j = i + 1
            while (j < end and lines[j].strip() and not ENTRY.match(lines[j]) and not lines[j].startswith("#")
                   and (lines[j].startswith((" ", "\t")) or not re.match(r"^[-*+]\s", lines[j]))):
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def find_heading(lines, pattern):
    return next((i for i, l in enumerate(lines) if pattern.match(l.strip())), None)


def daily_tokens(text):
    """Tokens Claude reads every time: everything above the `## Details` heading, or the whole file if there is none."""
    lines = text.split("\n")
    sup = find_heading(lines, SUPERSEDED)
    det = find_heading(lines, DETAILS)
    if det is not None and (sup is None or det < sup):
        return G.est_tokens("\n".join(lines[:det]))
    return G.est_tokens(text)


def entry_title(line, width=90):
    body = re.sub(r"^\s*[-*+]\s+", "", line)
    return G.clean_line(body, width)


def roll_text(text, cap):
    """(new_text, moved_titles, why_not). Over the cap, move the oldest top entries, word for word and in order,
    to the head of `## Details`. Entries stay live. Nothing is ever put below `## Superseded`."""
    if daily_tokens(text) <= cap:
        return text, [], None
    lines = text.split("\n")
    sup = find_heading(lines, SUPERSEDED)
    det = find_heading(lines, DETAILS)
    if det is not None and sup is not None and det > sup:
        return text, [], "the `## Details` heading sits below `## Superseded`, so rolling would mix live and replaced entries"
    if not entry_blocks(lines, 0, det if det is not None else (sup if sup is not None else len(lines))):
        return text, [], "no list entries to move (entries are lines starting with `- `)"
    if det is None:
        at = sup if sup is not None else len(lines)
        while at > 0 and not lines[at - 1].strip():
            at -= 1
        ins = ["", "## Details", "", DETAILS_INTRO, ""]
        lines[at:at] = ins
        det = at + 1
        if sup is not None:
            sup += len(ins)
    target = int(cap * 0.8)
    moved = []
    while G.est_tokens("\n".join(lines[:det])) > target:
        top = entry_blocks(lines, 0, det)
        if not top:
            break
        a, b = top[-1]
        block = lines[a:b]
        del lines[a:b]
        det -= len(block)
        if sup is not None:
            sup -= len(block)
        end = next((i for i in range(det + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        first = next((i for i in range(det + 1, end) if ENTRY.match(lines[i])), None)
        if first is None:
            first = end
            while first > det + 1 and not lines[first - 1].strip():
                first -= 1
            block = ([""] if lines[first - 1].strip() else []) + block + [""]
        lines[first:first] = block
        moved.insert(0, entry_title(next(l for l in block if l.strip())))
    new = "\n".join(lines)
    before = collections.Counter(l for l in text.split("\n") if l.strip())
    after = collections.Counter(l for l in new.split("\n") if l.strip())
    if before - after:  # safety net: every old line must still be there, word for word
        return text, [], "internal check failed, nothing changed"
    why = None
    if G.est_tokens("\n".join(new.split("\n")[:find_heading(new.split("\n"), DETAILS)])) > cap:
        why = "still over the cap after moving every entry (the text above `## Details` is too long)"
    return new, moved, why


def rule_files(files, cfg):
    names = {n.casefold() for n in cfg["rule_files"]}
    return [rel for rel in files if os.path.basename(rel).casefold() in names and not G.in_old_dir(rel)]


def do_rolls(root, files, texts, cfg, dry, no_fix, now, stamp):
    cap = cfg["rule_cap"] or cfg["cap"]
    out = []
    for rel in rule_files(files, cfg):
        text = texts.get(rel)
        if text is None:
            continue
        new, moved, why = roll_text(text, cap)
        if not moved and not why:
            continue
        item = {"file": rel, "moved": moved, "why": why, "cap": cap, "applied": False, "backup": None}
        full = os.path.join(root, rel)
        if moved and is_recent(root, rel, cfg, now):
            item["why"] = "edited in the last %d minutes, left alone" % cfg["recent_minutes"]
            item["moved"] = []
            item["held"] = len(moved)
        elif moved and not dry and not no_fix:
            if G.read_text(full) != text:
                item["why"] = "changed while Gardener was running, left alone"
                item["moved"] = []
            else:
                item["backup"] = backup_copy(root, rel, stamp)
                write_keep_time(full, new, full)
                item["applied"] = True
                append_log(root, "fix-log.md", "%s | %s | rolled %d entries to Details | backup: %s" % (
                    dt.date.fromtimestamp(now).isoformat(), rel, len(moved), item["backup"]))
        out.append(item)
    return out


# ---------------------------------------------------------------- (c) replaced and doubled-up rules

def live_region(lines):
    sup = find_heading(lines, SUPERSEDED)
    return sup if sup is not None else len(lines)


def find_date(line):
    m = DATE_LEAD.match(re.sub(r"^\s*[-*+]\s+", "", line))
    if not m:
        return None
    try:
        if m.group(1):
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if m.group(4):
            return dt.date(int(m.group(6)), MONTHS[m.group(5).lower()], int(m.group(4)))
        return dt.date(int(m.group(9)), MONTHS[m.group(7).lower()], int(m.group(8)))
    except (KeyError, ValueError):
        return None


def topic_of(line):
    """The question an entry answers: the words before its first colon, after any leading date."""
    body = re.sub(r"^\s*[-*+]\s+", "", line).replace("~~", "")
    body = DATE_LEAD.sub("", body, count=1)
    first = body.split("|")[0]
    first = first.split(":", 1)[0] if ":" in first else " ".join(first.split()[:6])
    t = re.sub(r"[^a-z0-9]+", " ", first.lower()).strip()
    return t if len(t) >= 3 else None


def live_entries(rel, text):
    lines = text.split("\n")
    out = []
    for a, b in entry_blocks(lines, 0, live_region(lines)):
        out.append({"file": rel, "line": a + 1, "text": lines[a].strip(), "date": find_date(lines[a])})
    return out


def find_replaced(files, texts, cfg):
    out = []
    for rel in rule_files(files, cfg):
        for e in live_entries(rel, texts.get(rel) or ""):
            if REPLACED.search(e["text"]):
                out.append(e)
    return out


def find_same_question(files, texts, cfg):
    groups = {}
    for rel in rule_files(files, cfg):
        for e in live_entries(rel, texts.get(rel) or ""):
            if REPLACED.search(e["text"]):
                continue
            t = topic_of(e["text"])
            if t:
                groups.setdefault((os.path.dirname(rel), t), []).append(e)
    out = []
    for (folder, t), ents in sorted(groups.items()):
        if len(ents) > 1:
            out.append({"topic": t, "entries": ents})
    return out


# ---------------------------------------------------------------- (d) idle projects

def idle_projects(root, files, cfg, now):
    out = []
    pdir = os.path.join(root, "projects")
    if not os.path.isdir(pdir) or os.path.islink(pdir):
        return out
    for p in sorted(os.listdir(pdir)):
        full = os.path.join(pdir, p)
        if not os.path.isdir(full) or os.path.islink(full) or p in G.SKIP_DIRS:
            continue
        prefix = os.path.join("projects", p) + os.sep
        times = [os.path.getmtime(os.path.join(root, f)) for f in files if f.startswith(prefix)]
        if times:
            age = int((now - max(times)) / 86400)
            if age > cfg["idle_days"]:
                out.append((os.path.join("projects", p), age))
    return out


# ---------------------------------------------------------------- (e) stray media

def find_stray_media(root, files, texts, cfg):
    media = cfg["media_folder"]
    idx = G.Index(files)
    linked = collections.defaultdict(set)
    for rel, text in texts.items():
        if text is None or not rel.lower().endswith((".md", ".markdown")):
            continue
        for _, _, cands in G.link_candidates(rel, text, root, idx):
            for c in cands:
                linked[c].add(rel)
    taken = {os.path.basename(f) for f in files if f.startswith(media + os.sep)}
    out = []
    for rel in sorted(files):
        if not media_kind(rel) or G.in_old_dir(rel) or rel.startswith(media + os.sep):
            continue
        name = os.path.basename(rel)
        item = {"file": rel, "kind": media_kind(rel), "size": os.path.getsize(os.path.join(root, rel)),
                "linked_from": sorted(linked.get(rel, [])), "dest": os.path.join(media, name), "clash": None}
        if name in taken:
            item["clash"] = "a file called %s is already in %s/" % (name, media)
        taken.add(name)
        out.append(item)
    return out


# ---------------------------------------------------------------- (f) skills not used lately

def parse_time(ts):
    try:
        return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


QUICK = re.compile(r'"name"\s*:\s*"Skill"|<command-name>|"(?:content|text)"\s*:\s*"\s*/')
SLASH_TAG = re.compile(r"<command-name>\s*/?([^<\s]+)\s*</command-name>")
SLASH_TEXT = re.compile(r"^\s*/([A-Za-z0-9][\w:.-]*)(?:\s|$)")


def names_in(obj):
    """Skill names used in one session-log line: Skill tool calls and /skill-name commands."""
    found = []
    msg = obj.get("message") if isinstance(obj, dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    blocks = [content] if isinstance(content, str) else (content if isinstance(content, list) else [])
    is_user = isinstance(obj, dict) and (obj.get("type") == "user" or (isinstance(msg, dict) and msg.get("role") == "user"))
    for b in blocks:
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Skill":
            inp = b.get("input") or {}
            n = inp.get("skill") or inp.get("name") or inp.get("command")
            if isinstance(n, str):
                found.append(n)
        text = b if isinstance(b, str) else (b.get("text") if isinstance(b, dict) and b.get("type") == "text" else None)
        if isinstance(text, str) and is_user:
            found += SLASH_TAG.findall(text)
            m = SLASH_TEXT.match(text)
            if m:
                found.append(m.group(1))
    out = []
    for n in found:
        n = n.strip().lstrip("/").lower()
        out.append(n)
        if ":" in n:
            out.append(n.split(":", 1)[1])
    return out


def read_usage(logs, now, lookback_days=400):
    """({skill name: newest use as a timestamp}, number of log files read), or (None, 0) when there are no logs."""
    base = os.path.expanduser(logs)
    if not os.path.isdir(base):
        return None, 0
    cutoff = now - lookback_days * 86400
    last, nfiles = {}, 0
    paths = []
    for cur, dirs, fs in os.walk(base):
        dirs.sort()
        paths += [os.path.join(cur, f) for f in sorted(fs) if f.endswith(".jsonl")]
    if not paths:
        return None, 0
    for p in paths:
        try:
            mt = os.path.getmtime(p)
            if mt < cutoff:
                continue
            nfiles += 1
            with open(p, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not QUICK.search(line):
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    names = names_in(obj)
                    if not names:
                        continue
                    when = parse_time(obj.get("timestamp")) or mt
                    for n in names:
                        if when > last.get(n, 0):
                            last[n] = when
        except OSError:
            continue
    return last, nfiles


def find_unused_skills(root, files, texts, cfg, now, logs):
    skills = G.find_skill_dirs(files)
    path = os.path.expanduser(logs)
    usage, nfiles = read_usage(path if os.path.isabs(path) else os.path.join(root, path), now)
    res = {"logs_found": usage is not None, "files_read": nfiles, "unused": [], "total": len(skills)}
    if usage is None:
        return res
    days = cfg["unused_skill_days"]
    for d, rel in sorted(skills.items()):
        label = G.skill_label(d, texts.get(rel) or "")
        last = max(usage.get(label.lower(), 0), usage.get(os.path.basename(d).lower(), 0))
        age_files = (now - G.newest_in(root, files, d)) / 86400
        if age_files <= days:
            continue  # too new to judge
        if last and (now - last) / 86400 <= days:
            continue
        res["unused"].append({"skill": label, "folder": d, "last_used_days": int((now - last) / 86400) if last else None})
    return res


# ---------------------------------------------------------------- (g) too many skills in one folder

def crowded_skill_folders(files, cfg):
    by_parent = collections.defaultdict(list)
    for d in G.find_skill_dirs(files):
        by_parent[os.path.dirname(d) or "."].append(os.path.basename(d) if d != "." else ".")
    return [(p, sorted(n)) for p, n in sorted(by_parent.items()) if len(n) > cfg["skills_per_folder"]]


# ---------------------------------------------------------------- moves on a recorded yes

def broken_count(root):
    files = G.scan_files(root)
    idx = G.Index(files)
    n = 0
    for rel in files:
        if rel.lower().endswith((".md", ".markdown")):
            t = G.read_text(os.path.join(root, rel))
            if t:
                n += len(G.find_links(rel, t, root, idx))
    return n


def wiki_resolve(t, here, fset):
    cands = [t, t + ".md", os.path.normpath(os.path.join(here, t)), os.path.normpath(os.path.join(here, t)) + ".md"]
    for c in cands:
        if c in fset:
            return c
    hits = [f for f in fset if f.endswith("/" + t + ".md") or f.endswith("/" + t)]
    return hits[0] if len(hits) == 1 else None


def retarget(text, rel_old, rel_new, moves, dir_moves, old_set, old_dirs, new_set):
    """Rewrite the path links in one note so they still reach the same files after a move. Returns (text, count)."""
    masked = G.mask_code(text)
    here_old = os.path.dirname(rel_old)
    here_new = os.path.dirname(rel_new)
    edits = []

    def mapped(p):
        if p in moves:
            return moves[p]
        for od, nd in dir_moves.items():
            if p == od:
                return nd
            if p.startswith(od + "/"):
                return nd + p[len(od):]
        return p

    for m in G.MDLINK.finditer(masked):
        raw = m.group(3)
        path_raw = raw
        tm = re.match(r'^(.*?)(\s+"[^"]*"|\s+\'[^\']*\')\s*$', raw)
        if tm:
            path_raw = tm.group(1)
        off = 0
        if path_raw.startswith("<") and path_raw.endswith(">"):
            path_raw, off = path_raw[1:-1], 1
        s = path_raw.strip()
        if not s or s.startswith("#") or G.SCHEME.match(s) or s.startswith("//"):
            continue
        pm = re.match(r"[^#?]*", s)
        pure = urllib.parse.unquote(pm.group(0))
        if not pure:
            continue
        lead = len(path_raw) - len(path_raw.lstrip())
        res = os.path.normpath(pure.lstrip("/")) if pure.startswith("/") else os.path.normpath(os.path.join(here_old, pure))
        if res.startswith(".."):
            continue
        cand = res if (res in old_set or res in old_dirs) else (res + ".md" if res + ".md" in old_set else None)
        if cand is None:
            continue
        new_t = mapped(cand)
        if cand != res and new_t.endswith(".md"):
            new_t = new_t[:-3]
        newp = "/" + new_t if pure.startswith("/") else os.path.relpath(new_t, here_new or ".")
        if newp == (pure if pure.startswith("/") else os.path.normpath(pure)):
            continue
        if "%" in pm.group(0):
            newp = urllib.parse.quote(newp, safe="/-_.~()")
        start = m.start(3) + off + lead
        edits.append((start, start + len(pm.group(0)), newp))

    for m in G.WIKI.finditer(masked):
        tm = re.match(r"[^|#^]*", m.group(2))
        target = tm.group(0).strip()
        t = target.replace("\\", "/")
        if "/" not in t:
            continue
        old_t = wiki_resolve(t, here_old, old_set)
        if old_t is None:
            continue
        new_t = mapped(old_t)
        if new_t == old_t or wiki_resolve(t, here_new, new_set) == new_t:
            continue
        newt = new_t[:-3] if (new_t.endswith(".md") and not t.endswith(".md")) else new_t
        start = m.start(2) + tm.start()
        edits.append((start, start + len(tm.group(0)), tm.group(0).replace(target, newt, 1)))

    for s, e, n in sorted(edits, key=lambda x: -x[0]):
        text = text[:s] + n + text[e:]
    return text, len(edits)


def plan_move(root, src_rel, dest_rel, is_dir, cfg, now):
    """Work out a move and every link rewrite it needs, without touching anything."""
    files = G.scan_files(root)
    old_set = set(files)
    old_dirs = set()
    for f in files:
        d = os.path.dirname(f)
        while d:
            old_dirs.add(d)
            d = os.path.dirname(d)
    moves, dir_moves = {}, {}
    if is_dir:
        dir_moves[posix(src_rel)] = posix(dest_rel)
        for f in files:
            if f.startswith(src_rel + os.sep):
                moves[f] = posix(os.path.join(dest_rel, os.path.relpath(f, src_rel)))
    else:
        moves[src_rel] = posix(dest_rel)
    new_set = (old_set - set(moves)) | set(moves.values())
    rewrites, recent = {}, []
    for rel in files:
        if rel in moves and is_recent(root, rel, cfg, now):
            recent.append(rel)
        if not rel.lower().endswith((".md", ".markdown")):
            continue
        text = G.read_text(os.path.join(root, rel))
        if not text:
            continue
        rel_new = moves.get(rel, rel)
        new_text, n = retarget(text, posix(rel), rel_new, moves, dir_moves, {posix(f) for f in old_set}, {posix(d) for d in old_dirs}, {posix(f) for f in new_set})
        if n:
            rewrites[rel] = (rel_new, new_text, n)
            # the index is written by Gardener itself, so a fresh one never blocks a move
            if rel != cfg["index_name"] and is_recent(root, rel, cfg, now) and rel not in recent:
                recent.append(rel)
    return {"moves": moves, "rewrites": rewrites, "recent": sorted(recent)}


def validate_target(root, path, cfg):
    """(rel, kind, dest_rel, error). kind is 'archive' for a folder or 'media' for a media file."""
    base = os.path.realpath(root)
    full = path if os.path.isabs(path) else os.path.join(base, path)
    if not os.path.lexists(full) and not os.path.isabs(path) and os.path.lexists(os.path.abspath(path)):
        full = os.path.abspath(path)
    if not os.path.lexists(full):
        return None, None, None, "that path does not exist inside the folder"
    if os.path.islink(full):
        return None, None, None, "that path is a link; Gardener does not move links"
    if not G.inside(base, full):
        return None, None, None, "that path is outside the folder, so Gardener will not touch it"
    rel = os.path.relpath(os.path.realpath(full), base)
    if rel == "." or rel.split(os.sep)[0] in G.SKIP_DIRS:
        return None, None, None, "that is the folder itself or a state or tool folder"
    arch, media = cfg["archive_folder"], cfg["media_folder"]
    if rel == arch or rel.startswith(arch + os.sep):
        return None, None, None, "that is already in %s/" % arch
    if rel == media or rel.startswith(media + os.sep):
        return None, None, None, "that is already in %s/" % media
    if os.path.isdir(full):
        dest = os.path.join(arch, os.path.basename(rel))
        if os.path.exists(os.path.join(base, dest)):
            return None, None, None, "%s already exists, so nothing was moved" % dest
        if (arch + os.sep).startswith(rel + os.sep):
            return None, None, None, "that folder holds the archive folder"
        return rel, "archive", dest, None
    if media_kind(rel):
        dest = os.path.join(media, os.path.basename(rel))
        if os.path.exists(os.path.join(base, dest)):
            return None, None, None, "%s already exists, so nothing was moved" % dest
        return rel, "media", dest, None
    return None, None, None, "only a project folder or a picture, audio or video file can be moved this way"


def record_yes(root, path, dry_run=False, now=None, out=None):
    """The user said yes to moving PATH. Archive a folder or move a media file, rewrite links, log it. Returns a result dict."""
    root = os.path.realpath(root)
    cfg = G.load_config(root)
    now = time.time() if now is None else now
    today = dt.date.fromtimestamp(now).isoformat()
    stamp = G.unique_stamp(root, dt.datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S"))
    rel, kind, dest, err = validate_target(root, path, cfg)
    res = {"path": path, "rel": rel, "kind": kind, "dest": dest, "status": None, "why": err, "rewritten": 0,
           "report": None, "report_path": None, "broken_before": None, "broken_after": None, "backups": []}
    if err:
        res["status"] = "refused"
    else:
        plan = plan_move(root, rel, dest, kind == "archive", cfg, now)
        res["rewritten"] = sum(n for _, _, n in plan["rewrites"].values())
        res["files_moved"] = len(plan["moves"])
        if plan["recent"]:
            res["status"] = "held"
            res["why"] = "edited in the last %d minutes: %s. Run the same command again later" % (
                cfg["recent_minutes"], ", ".join(plan["recent"][:3]))
        elif dry_run:
            res["status"] = "would_move"
        else:
            res["broken_before"] = broken_count(root)
            for old_rel in plan["rewrites"]:
                res["backups"].append(backup_copy(root, old_rel, stamp))
            os.makedirs(os.path.dirname(os.path.join(root, dest)), exist_ok=True)
            os.rename(os.path.join(root, rel), os.path.join(root, dest))
            for old_rel, (new_rel, new_text, n) in plan["rewrites"].items():
                full = os.path.join(root, new_rel)
                write_keep_time(full, new_text, full)
            res["broken_after"] = broken_count(root)
            res["status"] = "moved"
            append_log(root, "moves.md", "%s | moved | %s -> %s | links rewritten: %d | backups: .gardener/backups/%s/" % (
                today, posix(rel), posix(dest), res["rewritten"], stamp))
    if not dry_run:
        append_log(root, "yes-log.md", "%s | yes | %s | %s%s" % (today, path, res["status"], (" (%s)" % res["why"]) if res["why"] else ""))
    res["report"] = build_yes_report(today, res, dry_run, stamp)
    if not dry_run:
        folder = os.path.join(root, G.STATE_DIR)
        os.makedirs(folder, exist_ok=True)
        res["report_path"] = unique_report_path(folder, "yes-" + today)
        with open(res["report_path"], "w", encoding="utf-8") as fh:
            fh.write(res["report"])
    return res


def build_yes_report(today, r, dry, stamp):
    L = ["# Gardener report, %s: recorded yes%s" % (today, " (dry run, nothing changed)" if dry else ""), ""]
    what = {"archive": "archive the project folder", "media": "move the media file"}.get(r["kind"], "move")
    if r["status"] == "refused":
        L += ["- Nothing was moved. `%s`: %s." % (r["path"], r["why"])]
    elif r["status"] == "held":
        L += ["- Not moved yet. `%s`: %s." % (r["rel"], r["why"])]
    elif r["status"] == "would_move":
        L += ["- Would %s `%s` into `%s`, %d %s moved, %d %s rewritten so nothing breaks." % (
            what, r["rel"], r["dest"], r["files_moved"], "file" if r["files_moved"] == 1 else "files",
            r["rewritten"], "link" if r["rewritten"] == 1 else "links")]
    else:
        L += ["- Your yes was recorded and `%s` was moved into `%s`." % (r["rel"], r["dest"]),
              "- %d %s rewritten so they still point at the right place." % (r["rewritten"], "link" if r["rewritten"] == 1 else "links"),
              "- Broken links before: %d. After: %d." % (r["broken_before"], r["broken_after"])]
        if r["broken_after"] > r["broken_before"]:
            L.append("- More links are broken than before. The first thing to check is the backups below.")
        L += ["", "Nothing was deleted. To undo: move `%s` back to `%s`, then copy any file from `.gardener/backups/%s/` back over the original. The move is logged in `.gardener/moves.md`." % (r["dest"], r["rel"], stamp)]
    L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------- the weekly run

def plural(n, one, many=None):
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def run_weekly(root, cap=None, read=None, dry_run=False, no_fix=False, now=None, logs=None):
    root = os.path.realpath(root)
    cfg = G.load_config(root)
    if cap is not None:
        cfg["cap"] = cap
    now = time.time() if now is None else now
    today = dt.date.fromtimestamp(now).isoformat()
    stamp = G.unique_stamp(root, dt.datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S"))
    logs = logs or cfg["claude_logs"]

    files = G.scan_files(root)
    texts = {rel: G.read_text(os.path.join(root, rel)) for rel in files if rel.lower().endswith(G.TEXT_EXT)}

    index = do_index(root, files, texts, cfg, dry_run, no_fix, now, stamp) if cfg["check_index"] else None
    rolls = do_rolls(root, files, texts, cfg, dry_run, no_fix, now, stamp) if cfg["check_rules"] else []
    replaced = find_replaced(files, texts, cfg) if cfg["check_replaced"] else []
    same = find_same_question(files, texts, cfg) if cfg["check_same_question"] else []
    idle = idle_projects(root, files, cfg, now) if cfg["check_idle_archive"] else []
    media = find_stray_media(root, files, texts, cfg) if cfg["check_media"] else []
    unused = find_unused_skills(root, files, texts, cfg, now, logs) if cfg["check_unused_skills"] else None
    crowded = crowded_skill_folders(files, cfg) if cfg["check_skill_count"] else []

    res = {"index": index, "rolls": rolls, "replaced": replaced, "same_question": same, "idle": idle,
           "media": media, "unused": unused, "crowded": crowded, "path": None, "nfiles": len(files)}
    res["report"] = build_weekly_report(today, cfg, res, dry_run, no_fix, logs)
    if not dry_run:
        folder = os.path.join(root, G.STATE_DIR)
        os.makedirs(folder, exist_ok=True)
        res["path"] = unique_report_path(folder, "weekly-" + today)
        with open(res["path"], "w", encoding="utf-8") as fh:
            fh.write(res["report"])
    return res


FOLDER_ARG = '"<your notes folder>"'


def yes_hint(path):
    return "To say yes: `python3 ~/.claude/skills/gardener/scripts/gardener.py %s --record-yes \"%s\"`" % (FOLDER_ARG, posix(path))


def build_weekly_report(today, cfg, r, dry, no_fix, logs):
    hold = dry or no_fix
    L = ["# Gardener weekly report, %s%s" % (today, " (dry run, nothing changed)" if dry else ""), "",
         "Checked %s." % plural(r["nfiles"], "file")]
    mixup = len(r["replaced"]) + len(r["same_question"])
    L.append("- Old vs new: %s Claude might mix up." % plural(mixup, "thing"))
    ix = r["index"]
    if ix:
        words = {"written": "rebuilt (%d entries)" % ix["entries"], "would_write": "would be rebuilt (%d entries)" % ix["entries"],
                 "unchanged": "already up to date (%d entries)" % ix["entries"],
                 "foreign": "left alone: a file with that name exists that Gardener did not write",
                 "recent": "left alone: edited in the last hour"}
        L.append("- Index `%s`: %s." % (ix["name"], words[ix["status"]]))
    if cfg["check_rules"]:
        moved = sum(len(x["moved"]) for x in r["rolls"])
        rolled = [x for x in r["rolls"] if x["moved"]]
        L.append("- %s %s%s." % (plural(len(rolled), "rule file"), "would be rolled" if hold else "rolled",
                 " (%s moved to Details)" % plural(moved, "entry", "entries") if rolled else ""))
    if cfg["check_replaced"]:
        n = len(r["replaced"])
        L.append("- %s that %s replaced but still %s above the Superseded line." % (
            plural(n, "entry", "entries"), "looks" if n == 1 else "look", "sits" if n == 1 else "sit"))
    if cfg["check_same_question"]:
        L.append("- %s of live entries answering the same question." % plural(len(r["same_question"]), "pair"))
    if cfg["check_idle_archive"]:
        L.append("- %s idle for more than %d days: keep or archive?" % (plural(len(r["idle"]), "project"), cfg["idle_days"]))
    if cfg["check_media"]:
        L.append("- %s sitting in your notes instead of `%s/`." % (plural(len(r["media"]), "stray media file"), cfg["media_folder"]))
    un = r["unused"]
    if un is not None:
        if un["logs_found"]:
            L.append("- %s not used in %d days." % (plural(len(un["unused"]), "skill"), cfg["unused_skill_days"]))
        else:
            L.append("- Unused skills: not checked, Claude Code's session logs were not found.")
    if cfg["check_skill_count"]:
        L.append("- %s holding more than %d skills." % (plural(len(r["crowded"]), "folder"), cfg["skills_per_folder"]))
    L += ["", "Nothing was deleted. Anything marked Proposal needs your yes before it changes."]

    if ix and ix["status"] in ("written", "would_write"):
        L += ["", "## Index", "- `%s` %s. It lists every skill and note with its one-line summary, so Claude finds the current version first.%s" % (
            ix["name"], "would be rebuilt" if hold else "was rebuilt",
            " The old copy is saved in `%s`." % ix["backup"] if ix.get("backup") else "")]
    if ix and ix["status"] == "foreign":
        L += ["", "## Index (Proposal)", "- `%s` already exists and Gardener did not write it, so it was not touched. Proposed fix: set `\"index_name\"` in `.gardener.json` to another name, such as `GARDENER-INDEX.md`." % ix["name"]]
    rolled = [x for x in r["rolls"] if x["moved"] or x.get("held")]
    if rolled or any(x["why"] for x in r["rolls"]):
        L += ["", "## Rule files rolled"]
        for x in r["rolls"]:
            if x["moved"]:
                L.append("- `%s` was over %s tokens. %s moved to the top of `## Details`, word for word. They are still live.%s" % (
                    x["file"], format(x["cap"], ","), plural(len(x["moved"]), "entry", "entries") + (" would be" if hold else ""),
                    "" if hold else " Backup: `%s`." % x["backup"]))
                for t in x["moved"][:8]:
                    L.append("  - %s" % t)
                if len(x["moved"]) > 8:
                    L.append("  - and %d more" % (len(x["moved"]) - 8))
                if x["why"]:
                    L.append("  - Note: %s." % x["why"])
            elif x["why"]:
                L.append("- `%s`: not rolled, %s." % (x["file"], x["why"]))
    if r["replaced"]:
        L += ["", "## Looks replaced, still above the Superseded line (Proposal)"]
        for e in r["replaced"]:
            L.append("- `%s` line %d: \"%s\"" % (e["file"], e["line"], G.clean_line(re.sub(r"^\s*[-*+]\s+", "", e["text"]), 100)))
        L.append("Proposed fix: for each one you confirm, move it below the `## Superseded` line. Nothing changes without your yes.")
    if r["same_question"]:
        L += ["", "## Two live entries answering the same question (Proposal)"]
        for g in r["same_question"]:
            L += ["", "**%s**" % g["topic"]]
            ents = sorted(g["entries"], key=lambda e: (e["date"] or dt.date.min, -e["line"]), reverse=True)
            for n, e in enumerate(ents):
                L.append("- `%s` line %d%s: \"%s\"%s" % (e["file"], e["line"], " (%s)" % e["date"].isoformat() if e["date"] else "",
                         G.clean_line(re.sub(r"^\s*[-*+]\s+", "", e["text"]), 100), " (looks newest)" if n == 0 else ""))
            L.append("Proposed fix: keep the newest, move the older one below `## Superseded`, only with your yes.")
    if r["idle"]:
        L += ["", "## Idle projects: keep or archive? (Proposal)"]
        for rel, age in r["idle"]:
            L += ["- `%s`: nothing changed for %d days. Keep it, or archive it into `%s/` (a move, never a delete; links are rewritten)." % (posix(rel), age, cfg["archive_folder"]),
                  "  %s" % yes_hint(rel)]
    if r["media"]:
        L += ["", "## Stray media (Proposal)"]
        for m in r["media"]:
            link = "linked from %s" % ", ".join("`%s`" % f for f in m["linked_from"][:3]) if m["linked_from"] else "not linked from any note"
            L.append("- `%s` (%s, %s, %s). Proposed fix: move it to `%s`%s." % (
                posix(m["file"]), m["kind"], human_size(m["size"]), link, posix(m["dest"]),
                ", with links rewritten" if m["linked_from"] else ""))
            if m["clash"]:
                L.append("  Blocked: %s. Rename one first." % m["clash"])
            else:
                L.append("  %s" % yes_hint(m["file"]))
    if un is not None and un["logs_found"] and un["unused"]:
        L += ["", "## Skills not used in %d days (Proposal)" % cfg["unused_skill_days"]]
        for u in un["unused"]:
            when = "last used %d days ago" % u["last_used_days"] if u["last_used_days"] is not None else "no use found in the logs"
            L.append("- `%s` (`%s`): %s. Proposed fix: archive it, or merge it into a skill that does the same job." % (u["skill"], posix(u["folder"]), when))
        L.append("Read from Claude Code's own session logs (%s). Only skills older than %d days are judged." % (logs, cfg["unused_skill_days"]))
    if un is not None and not un["logs_found"]:
        L += ["", "## Unused skills (skipped)", "- Claude Code's session logs were not found at `%s`, so skill use could not be counted. Nothing was guessed." % logs]
    if r["crowded"]:
        L += ["", "## Too many skills in one folder (Proposal)"]
        for parent, names in r["crowded"]:
            L.append("- `%s` holds %d skills (limit %d): %s. Proposed fix: merge the ones that do nearly the same job. The monthly pass lists the closest pairs." % (
                posix(parent), len(names), cfg["skills_per_folder"], ", ".join(names[:12]) + (", and more" if len(names) > 12 else "")))
    L.append("")
    return "\n".join(L)
