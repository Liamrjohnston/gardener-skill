#!/usr/bin/env python3
"""Gardener 2.0: a tidy-up check for a folder of notes that Claude reads, in three rhythms.

    python3 gardener.py [FOLDER] [--nightly | --weekly | --monthly] [--dry-run] [--no-fix]
                        [--record-yes PATH] [--cap 2000] [--read PATH_OR_GLOB ...]

NIGHTLY (default): what changed since the last run, broken links, files that are too long,
  empty files, old inbox items, idle projects, and "old vs new" problems (duplicate versions,
  facts that disagree, links to parked projects). Fixes only links it can prove were moved.
WEEKLY (gardener_weekly.py): rebuilds an index, rolls long rule files, flags replaced or
  doubled-up rules, proposes archiving idle projects and moving stray media, finds unused
  skills and crowded skill folders.
MONTHLY (gardener_monthly.py): prepares the list of note and skill pairs for Claude to judge.

It never deletes anything, never touches anything outside FOLDER, makes a backup copy before
it changes a file, and moves or archives something only after the user's yes (--record-yes).
Python 3 standard library only. No network.
"""
import argparse
import datetime as dt
import fnmatch
import json
import math
import os
import re
import shutil
import sys
import time
import urllib.parse

sys.dont_write_bytecode = True

VERSION = "2.0.0"
STATE_DIR = ".gardener"
SKIP_DIRS = {".git", "node_modules", ".obsidian", ".trash", ".venv", "__pycache__", STATE_DIR}
DEFAULT_READ = ["CLAUDE.md", "AGENTS.md", "MEMORY.md"]
DEFAULTS = {
    # shared
    "cap": 2000, "read": [], "inbox_days": 7, "idle_days": 14, "recent_minutes": 60,
    # nightly checks (set any to false to switch it off)
    "check_changes": True, "check_links": True, "check_size": True, "check_empty": True,
    "check_inbox": True, "check_idle": True,
    "check_duplicates": True, "check_conflicts": True, "check_stale_pointers": True,
    # weekly checks
    "check_index": True, "index_name": "INDEX.md", "index_max_entries": 1000,
    "check_rules": True, "rule_files": ["decisions.md", "preferences.md"], "rule_cap": None,
    "check_replaced": True, "check_same_question": True,
    "check_idle_archive": True, "archive_folder": "archive",
    "check_media": True, "media_folder": "media",
    "check_unused_skills": True, "unused_skill_days": 60, "claude_logs": "~/.claude/projects",
    "check_skill_count": True, "skills_per_folder": 15,
    # monthly preparation
    "check_merge_pairs": True, "merge_overlap": 0.5, "max_pairs": 15,
    "check_changed_skills": True, "changed_skill_days": 30,
}
OLD_DIRS = {"archive", "old"}
TEXT_EXT = (".md", ".markdown", ".txt")
FRONT_KEYS = {"name", "description", "version", "tags", "title", "date", "created", "updated",
              "author", "aliases", "type", "note", "example", "tip", "warning", "important", "todo"}
IGNORE_EMPTY = {".gitkeep", ".keep", "__init__.py", ".DS_Store"}

WIKI = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
MDLINK = re.compile(r"(!?)\[([^\]\n]*)\]\(([^)\n]+)\)")
FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.S | re.M)
INLINE = re.compile(r"`[^`\n]*`")
SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def est_tokens(text):
    return math.ceil(len(text) / 4)


def mask_code(text):
    """Blank out code (same length) so links shown as examples are not checked."""
    blank = lambda m: re.sub(r"[^\n]", " ", m.group(0))
    return INLINE.sub(blank, FENCE.sub(blank, text))


def inside(root, path):
    root = os.path.realpath(root)
    path = os.path.realpath(path)
    return path == root or path.startswith(root + os.sep)


def scan_files(root):
    """Every regular file inside root (relative paths), skipping state and tool folders and symlinks."""
    out = []
    for cur, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(cur, d)))
        for f in sorted(files):
            p = os.path.join(cur, f)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            out.append(os.path.relpath(p, root))
    return out


class Index:
    def __init__(self, files):
        self.files = files
        self.set = set(files)
        self.by_name = {}
        self.by_stem = {}
        for rel in files:
            name = os.path.basename(rel)
            self.by_name.setdefault(name, []).append(rel)
            self.by_stem.setdefault(os.path.splitext(name)[0].casefold(), []).append(rel)
        self.names_cf = {n.casefold() for n in self.by_name}


def load_config(root):
    cfg = dict(DEFAULTS)
    p = os.path.join(root, ".gardener.json")
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                for k, default in DEFAULTS.items():
                    if k in data and _fits(data[k], default):
                        cfg[k] = data[k]
        except (OSError, ValueError):
            pass
    for k in ("index_name", "archive_folder", "media_folder"):
        if not safe_relative_name(cfg[k], single=(k == "index_name")):
            cfg[k] = DEFAULTS[k]
    return cfg


def _fits(value, default):
    """A config value is used only if it has the same kind as the default (so a typo cannot crash a run)."""
    if default is None:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return isinstance(value, str) and bool(value.strip())


def safe_relative_name(value, single=False):
    """A folder or file name from the config must stay inside the notes folder."""
    if not isinstance(value, str) or not value.strip() or os.path.isabs(value) or value.startswith("~"):
        return False
    norm = os.path.normpath(value)
    if norm.startswith("..") or norm == "." or norm.split(os.sep)[0] in SKIP_DIRS:
        return False
    return not (single and os.sep in norm)


def read_text(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None


def find_links(rel, text, root, idx):
    """Return broken links: dicts with kind, line, link, target, and an optional proposed edit."""
    masked = mask_code(text)
    broken = []
    here = os.path.dirname(rel)

    def line_of(pos):
        return text.count("\n", 0, pos) + 1

    for m in WIKI.finditer(masked):
        inner = m.group(2)
        tm = re.match(r"[^|#^]*", inner)
        target = tm.group(0).strip()
        if not target:
            continue
        t = target.replace("\\", "/")
        ok = False
        if "/" in t:
            cands = [t, t + ".md", os.path.normpath(os.path.join(here, t)), os.path.normpath(os.path.join(here, t)) + ".md"]
            ok = any(c in idx.set for c in cands) or any(f.endswith("/" + t + ".md") or f.endswith("/" + t) for f in idx.files)
        else:
            ok = t.casefold() in idx.names_cf or t.casefold() in idx.by_stem
        if ok:
            continue
        item = {"kind": "wiki", "line": line_of(m.start()), "link": m.group(0), "target": target, "fix": None, "why": None}
        if "/" in t:
            base = os.path.basename(t)
            fname = base if os.path.splitext(base)[1] else base + ".md"
            cands = idx.by_name.get(fname, [])
            if len(cands) == 1:
                new = cands[0][:-3] if cands[0].endswith(".md") and not base.endswith(".md") else cands[0]
                start = m.start(2) + tm.start()
                item["fix"] = (start, start + len(tm.group(0)), tm.group(0).replace(target, new, 1), cands[0])
            elif len(cands) > 1:
                item["why"] = "several files with that name: " + ", ".join(cands[:4])
            else:
                item["why"] = "no file with that name anywhere in the folder"
        else:
            item["why"] = "no note with that name anywhere in the folder"
        broken.append(item)

    for m in MDLINK.finditer(masked):
        raw = m.group(3)
        path_raw = raw
        tm = re.match(r'^(.*?)(\s+"[^"]*"|\s+\'[^\']*\')\s*$', raw)
        if tm:
            path_raw = tm.group(1)
        off = 0
        if path_raw.startswith("<") and path_raw.endswith(">"):
            path_raw, off = path_raw[1:-1], 1
        path_raw_s = path_raw.strip()
        if not path_raw_s or path_raw_s.startswith("#") or SCHEME.match(path_raw_s) or path_raw_s.startswith("//"):
            continue
        pm = re.match(r"[^#?]*", path_raw_s)
        pure = urllib.parse.unquote(pm.group(0))
        if not pure:
            continue
        lead = len(path_raw) - len(path_raw.lstrip())
        if pure.startswith("/"):
            res = os.path.normpath(pure.lstrip("/"))
        else:
            res = os.path.normpath(os.path.join(here, pure))
        if res.startswith(".."):
            continue  # points outside the folder: not ours to judge
        if res in idx.set or os.path.isdir(os.path.join(root, res)) or (res + ".md") in idx.set:
            continue
        item = {"kind": "markdown", "line": line_of(m.start()), "link": m.group(0), "target": pure, "fix": None, "why": None}
        cands = idx.by_name.get(os.path.basename(res), []) if os.path.basename(res) else []
        if len(cands) == 1:
            if pure.startswith("/"):
                newp = "/" + cands[0].replace(os.sep, "/")
            else:
                newp = os.path.relpath(cands[0], here or ".").replace(os.sep, "/")
            if "%" in pm.group(0):
                newp = urllib.parse.quote(newp, safe="/-_.~()")
            start = m.start(3) + off + lead
            item["fix"] = (start, start + len(pm.group(0)), newp, cands[0])
        elif len(cands) > 1:
            item["why"] = "several files with that name: " + ", ".join(cands[:4])
        else:
            item["why"] = "no file with that name anywhere in the folder"
        broken.append(item)
    return broken


def matches_read(rel, patterns):
    name = os.path.basename(rel)
    for p in patterns:
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(name, p) or rel == p.lstrip("./"):
            return True
    return False


# ---------------------------------------------------------------- old vs new checks

def in_old_dir(rel):
    return any(p.casefold() in OLD_DIRS for p in rel.replace("\\", "/").split("/")[:-1])


def in_memory_dir(rel):
    return any(p.casefold() == "memory" for p in rel.replace("\\", "/").split("/")[:-1])


def is_always_read(rel, patterns):
    return rel.lower().endswith(TEXT_EXT) and not in_old_dir(rel) and (matches_read(rel, patterns) or in_memory_dir(rel))


def strip_markers(name):
    """Name without version markers (v2, old, new, final, copy, backup, (1), dates). Returns (clean, kinds)."""
    kinds = set()
    s = name.casefold()
    for pat, kind in ((r"\(\d+\)", "copy"), (r"\d{4}-\d{2}(?:-\d{2})?", "date"), (r"(?<!\d)\d{8}(?!\d)", "date")):
        s2 = re.sub(pat, " ", s)
        if s2 != s:
            kinds.add(kind)
        s = s2
    keep = []
    for t in re.split(r"[-_.\s]+", s):
        if not t:
            continue
        if re.fullmatch(r"v\d+(?:\d*)", t) or t in ("old", "new", "final", "copy", "backup", "bak"):
            kinds.add("marker")
        else:
            keep.append(t)
    return "-".join(keep), kinds


def skill_name(text):
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return None
    for line in m.group(1).splitlines():
        k = re.match(r"^name\s*:\s*(.+?)\s*$", line)
        if k:
            return k.group(1).strip("\"' ")
    return None


def find_duplicates(root, files, texts):
    """Groups of items that look like two versions of the same thing."""
    mt = lambda rel: os.path.getmtime(os.path.join(root, rel))
    skill_dirs = {}
    for rel in files:
        if os.path.basename(rel) == "SKILL.md" and not in_old_dir(rel):
            skill_dirs[os.path.dirname(rel) or "."] = rel
    item_time = {}
    for d in skill_dirs:
        times = [mt(f) for f in files if d == "." or f.startswith(d + os.sep)]
        item_time[d] = max(times) if times else 0
    keys = {}
    reasons = {}

    def add(key, item, why):
        keys.setdefault(key, set()).add(item)
        reasons.setdefault(key, set()).add(why)

    for d, rel in skill_dirs.items():
        nm = skill_name(texts.get(rel) or "")
        if nm:
            clean, _ = strip_markers(re.sub(r"[\s_]+", "-", nm))
            if clean:
                add(("skillname", clean), d, "same skill name")
        parent, base = os.path.split(d)
        clean, kinds = strip_markers(base)
        if clean and d != ".":
            add(("dir", parent, clean), d, "names match once version markers are removed")
    for rel in files:
        base = os.path.basename(rel)
        if in_old_dir(rel) or base == "SKILL.md" or not rel.lower().endswith(TEXT_EXT):
            continue
        clean, kinds = strip_markers(os.path.splitext(base)[0])
        if clean:
            add(("file", os.path.dirname(rel), clean, os.path.splitext(base)[1].lower()), rel, "names match once version markers are removed")
            item_time[rel] = mt(rel)
    seen, groups = set(), []
    for key, items in keys.items():
        if len(items) < 2:
            continue
        if key[0] in ("dir", "file"):
            # a dated series (log-2026-10, log-2026-11) is normal, not a duplicate
            if all(strip_markers(os.path.splitext(os.path.basename(i))[0] if key[0] == "file" else os.path.basename(i))[1] == {"date"} for i in items):
                continue
        fs = frozenset(items)
        if fs in seen:
            continue
        seen.add(fs)
        members = sorted(items, key=lambda i: (-item_time.get(i, 0), i))
        groups.append({"label": key[-1] if key[0] != "file" else key[2], "items": [(i, item_time.get(i, 0)) for i in members],
                       "why": sorted(r for k, rs in reasons.items() if frozenset(keys[k]) == fs for r in rs)})
    groups.sort(key=lambda g: g["items"][0][0])
    return groups


BOLD_A = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?\*\*([^*\n]{1,40}?)\s*[:=]\s*\*\*\s*(\S.*)$")
BOLD_B = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?\*\*([^*\n]{1,40}?)\*\*\s*[:=]\s*(\S.*)$")
PLAIN = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?([A-Za-z][A-Za-z '/&_-]{0,38}?)\s*[:=]\s*(\S.*)$")


def norm_label(s):
    return re.sub(r"[^a-z0-9]+", " ", s.casefold()).strip()


def norm_value(s):
    s = re.sub(r"[*_`]", "", s.casefold())
    s = re.sub(r"(?<=\d),(?=\d{3})", "", s)
    return re.sub(r"\s+", " ", s).strip().rstrip(".,;:")


def fact_lines(text):
    """(line number, label, value, raw line) for Label: value facts, skipping front matter and code."""
    start = 0
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                start = i + 1
                break
    masked = mask_code(text).split("\n")
    out = []
    for i in range(start, len(masked)):
        line = masked[i]
        if not line.strip() or line.lstrip().startswith(("#", ">", "|")):
            continue
        m = BOLD_A.match(line) or BOLD_B.match(line) or PLAIN.match(line)
        if not m:
            continue
        label, value = m.group(1).strip(), m.group(2).strip()
        nl = norm_label(label)
        if not nl or len(nl.split()) > 5 or nl in FRONT_KEYS or value.startswith("//") or not norm_value(value):
            continue
        out.append((i + 1, label, value, lines[i].strip()))
    return out


def find_conflicts(root, files, texts, patterns):
    by_label = {}
    for rel in files:
        if not is_always_read(rel, patterns) or texts.get(rel) is None:
            continue
        mtime = os.path.getmtime(os.path.join(root, rel))
        for ln, label, value, raw in fact_lines(texts[rel]):
            by_label.setdefault(norm_label(label), []).append({"file": rel, "line": ln, "label": label, "value": norm_value(value), "raw": raw, "mtime": mtime})
    out = []
    for nl, ents in sorted(by_label.items()):
        if len({e["value"] for e in ents}) < 2:
            continue
        top = max(e["mtime"] for e in ents)
        newest = [e for e in ents if e["mtime"] == top]
        for e in ents:
            e["newest"] = len(newest) == 1 and e is newest[0]
        out.append({"label": ents[0]["label"], "entries": ents})
    return out


def link_candidates(rel, text, root, idx):
    """(line, link text, [paths it points at]) for every link in a file."""
    masked = mask_code(text)
    here = os.path.dirname(rel)
    out = []
    line_of = lambda pos: text.count("\n", 0, pos) + 1
    for m in WIKI.finditer(masked):
        t = re.match(r"[^|#^]*", m.group(2)).group(0).strip().replace("\\", "/")
        if not t:
            continue
        if "/" in t:
            cands = [c for c in (t, t + ".md", os.path.normpath(os.path.join(here, t)), os.path.normpath(os.path.join(here, t)) + ".md") if c in idx.set]
            if not cands:
                cands = [f for f in idx.files if f.endswith("/" + t + ".md") or f.endswith("/" + t)]
        else:
            cands = list(idx.by_name.get(t, [])) + list(idx.by_name.get(t + ".md", []))
            if not cands:
                cands = list(idx.by_stem.get(t.casefold(), []))
        if cands:
            out.append((line_of(m.start()), t, sorted(set(cands))))
    for m in MDLINK.finditer(masked):
        raw = m.group(3).strip()
        tm = re.match(r'^(.*?)(\s+"[^"]*"|\s+\'[^\']*\')\s*$', raw)
        if tm:
            raw = tm.group(1).strip()
        if raw.startswith("<") and raw.endswith(">"):
            raw = raw[1:-1]
        if not raw or raw.startswith("#") or SCHEME.match(raw) or raw.startswith("//"):
            continue
        pure = urllib.parse.unquote(re.match(r"[^#?]*", raw).group(0))
        if not pure:
            continue
        res = os.path.normpath(pure.lstrip("/")) if pure.startswith("/") else os.path.normpath(os.path.join(here, pure))
        if res.startswith(".."):
            continue
        if res in idx.set or (res + ".md") in idx.set or os.path.isdir(os.path.join(root, res)):
            out.append((line_of(m.start()), pure, [res]))
    return out


def find_stale_pointers(root, files, texts, patterns, idx, idle):
    idle_map = {p: age for p, age in idle}
    out = []
    for rel in files:
        if not matches_read(rel, patterns) or not rel.lower().endswith(TEXT_EXT) or in_old_dir(rel) or texts.get(rel) is None:
            continue
        for ln, target, cands in link_candidates(rel, texts[rel], root, idx):
            whys = []
            for c in cands:
                c = c.replace(os.sep, "/")
                why = None
                for p, age in idle_map.items():
                    pn = p.replace(os.sep, "/")
                    if (c == pn or c.startswith(pn + "/")) and not rel.replace(os.sep, "/").startswith(pn + "/"):
                        why = "the project `%s` has had no changes for %d days" % (pn, age)
                if why is None and in_old_dir(c + "/x"):
                    why = "it sits in an archive or old folder"
                whys.append(why)
            if whys and all(whys):
                out.append({"file": rel, "line": ln, "target": target, "why": whys[0]})
    out.sort(key=lambda b: (b["file"], b["line"]))
    return out


# ---------------------------------------------------------------- shared helpers (weekly and monthly use these)

def front_matter(text):
    """The simple key: value lines between the opening and closing --- of a note, as a dict."""
    m = re.match(r"^---\s*\n(.*?)\n---", text or "", re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            k = re.match(r"^([A-Za-z_-]+)\s*:\s*(.*?)\s*$", line)
            if k:
                out[k.group(1).lower()] = k.group(2).strip("\"' ")
    return out


def clean_line(s, width=140):
    s = re.sub(r"!?\[\[([^\]|]*\|)?([^\]]*)\]\]", r"\2", s)
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[*_`>#]+", "", s)
    s = re.sub(r"\s+", " ", s).strip(" -|:")
    return s if len(s) <= width else s[:width - 3].rstrip() + "..."


def summary_of(text):
    """One line saying what a note is: front matter summary or description, else the first real line."""
    fm = front_matter(text)
    for k in ("summary", "description"):
        if fm.get(k):
            return clean_line(fm[k])
    body = re.sub(r"^---\s*\n.*?\n---\s*\n?", "", text or "", flags=re.S)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    heading = None
    in_code = False
    for line in body.splitlines():
        t = line.strip()
        if t.startswith(("```", "~~~")):
            in_code = not in_code
            continue
        if in_code or not t or t in ("---", "***"):
            continue
        if t.startswith("#"):
            heading = heading or clean_line(t)
            continue
        c = clean_line(t)
        if c:
            return c
    return heading or ""


def find_skill_dirs(files):
    """{folder: path of its SKILL.md} for every skill outside archive and old folders."""
    out = {}
    for rel in files:
        if os.path.basename(rel) == "SKILL.md" and not in_old_dir(rel):
            out[os.path.dirname(rel) or "."] = rel
    return out


def newest_in(root, files, folder):
    times = [os.path.getmtime(os.path.join(root, f)) for f in files
             if folder == "." or f == folder or f.startswith(folder + os.sep)]
    return max(times) if times else 0


def skill_label(folder, text):
    return skill_name(text or "") or os.path.basename(folder.rstrip(os.sep)) or folder


def unique_stamp(root, stamp):
    """A backup folder name nobody has used yet, so two runs in the same second never overwrite each other's backups."""
    base = os.path.join(root, STATE_DIR, "backups")
    name, n = stamp, 2
    while os.path.exists(os.path.join(base, name)):
        name = "%s-%d" % (stamp, n)
        n += 1
    return name


def snapshot_now(root, files):
    out = {}
    for rel in files:
        try:
            st = os.stat(os.path.join(root, rel))
        except OSError:
            continue
        out[rel.replace(os.sep, "/")] = [int(st.st_mtime), st.st_size]
    return out


def changes_since_last(root, files, now):
    """New, edited and gone files since the last real nightly run (None-free: first run is flagged)."""
    cur = snapshot_now(root, files)
    p = os.path.join(root, STATE_DIR, "state.json")
    prev = None
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            prev = data.get("files") if isinstance(data, dict) else None
        except (OSError, ValueError):
            prev = None
    if not isinstance(prev, dict):
        return {"first": True, "new": [], "edited": [], "gone": []}
    new = sorted(k for k in cur if k not in prev)
    gone = sorted(k for k in prev if k not in cur)
    edited = sorted(k for k in cur if k in prev and cur[k] != prev[k])
    return {"first": False, "new": new, "edited": edited, "gone": gone}


def save_snapshot(root, now):
    """Remember every file's edit time and size, so the next nightly run can say what changed."""
    files = scan_files(root)
    os.makedirs(os.path.join(root, STATE_DIR), exist_ok=True)
    p = os.path.join(root, STATE_DIR, "state.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"saved": dt.datetime.fromtimestamp(now).isoformat(timespec="seconds"),
                   "files": snapshot_now(root, files)}, fh, indent=0, sort_keys=True)
    os.replace(tmp, p)


def run(root, cap=None, read=None, dry_run=False, no_fix=False, now=None, out=None):
    root = os.path.realpath(root)
    cfg = load_config(root)
    if cap is not None:
        cfg["cap"] = cap
    patterns = list(DEFAULT_READ) + list(cfg["read"]) + list(read or [])
    now = time.time() if now is None else now
    today = dt.date.fromtimestamp(now).isoformat()
    stamp = unique_stamp(root, dt.datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S"))

    files = scan_files(root)
    idx = Index(files)
    over, empty, broken, inbox, idle = [], [], [], [], []
    unreadable = []
    texts = {}

    for rel in files:
        full = os.path.join(root, rel)
        size = os.path.getsize(full)
        name = os.path.basename(rel)
        text = None
        if rel.lower().endswith((".md", ".markdown", ".txt")):
            text = read_text(full)
            texts[rel] = text
        if cfg["check_empty"] and name not in IGNORE_EMPTY and (size == 0 or (text is not None and not text.strip())):
            empty.append(rel)
            continue
        if text is None:
            continue
        if cfg["check_size"] and matches_read(rel, patterns):
            tok = est_tokens(text)
            if tok > cfg["cap"]:
                over.append((rel, tok))
        if cfg["check_links"] and rel.lower().endswith((".md", ".markdown")):
            for b in find_links(rel, text, root, idx):
                b["file"] = rel
                broken.append(b)

    # inbox items and idle projects, only if those folders exist
    for d in os.listdir(root):
        full = os.path.join(root, d)
        if cfg["check_inbox"] and os.path.isdir(full) and not os.path.islink(full) and d.lower() == "inbox":
            for rel in files:
                if rel.startswith(d + os.sep):
                    age = (now - os.path.getmtime(os.path.join(root, rel))) / 86400
                    if age > cfg["inbox_days"]:
                        inbox.append((rel, int(age)))
        if cfg["check_idle"] and os.path.isdir(full) and not os.path.islink(full) and d.lower() == "projects":
            for p in sorted(os.listdir(full)):
                pdir = os.path.join(full, p)
                if not os.path.isdir(pdir) or p in SKIP_DIRS:
                    continue
                newest = 0
                for rel in files:
                    if rel.startswith(os.path.join(d, p) + os.sep):
                        newest = max(newest, os.path.getmtime(os.path.join(root, rel)))
                if newest:
                    age = (now - newest) / 86400
                    if age > cfg["idle_days"]:
                        idle.append((os.path.join(d, p), int(age)))

    changes = changes_since_last(root, files, now) if cfg["check_changes"] else None

    # old vs new checks: report only, never change anything
    duplicates = find_duplicates(root, files, texts) if cfg["check_duplicates"] else []
    conflicts = find_conflicts(root, files, texts, patterns) if cfg["check_conflicts"] else []
    stale = find_stale_pointers(root, files, texts, patterns, idx, idle) if cfg["check_stale_pointers"] else []

    # fixes: only provable moved links, backup first, skip recent files
    fixed, skipped_recent, proposals = [], [], []
    by_file = {}
    for b in broken:
        by_file.setdefault(b["file"], []).append(b)
    backup_dir = os.path.join(root, STATE_DIR, "backups", stamp)
    for rel, items in by_file.items():
        full = os.path.join(root, rel)
        fixable = [b for b in items if b["fix"]]
        for b in items:
            if not b["fix"]:
                proposals.append(b)
        if not fixable:
            continue
        recent = (now - os.path.getmtime(full)) < cfg["recent_minutes"] * 60
        if no_fix or recent:
            for b in fixable:
                b["why"] = ("file edited in the last %d minutes, left alone" % cfg["recent_minutes"]) if recent else "fixing is switched off (--no-fix)"
                (skipped_recent if recent else proposals).append(b)
            continue
        if dry_run:
            for b in fixable:
                fixed.append((rel, b, None, True))
            continue
        text = read_text(full)
        if text is None:
            continue
        bpath = os.path.join(backup_dir, rel)
        if not inside(root, bpath):
            continue
        os.makedirs(os.path.dirname(bpath), exist_ok=True)
        shutil.copy2(full, bpath)
        new_text = text
        for b in sorted(fixable, key=lambda x: -x["fix"][0]):
            s, e, newtxt, _ = b["fix"]
            new_text = new_text[:s] + newtxt + new_text[e:]
        tmp = full + ".gardener-tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(new_text)
        shutil.copystat(full, tmp)
        os.replace(tmp, full)
        # keep the file's old edit time so the fix does not look like a fresh human edit
        for b in fixable:
            fixed.append((rel, b, os.path.relpath(bpath, root), False))
        os.makedirs(os.path.join(root, STATE_DIR), exist_ok=True)
        with open(os.path.join(root, STATE_DIR, "fix-log.md"), "a", encoding="utf-8") as lg:
            for b in fixable:
                lg.write("%s | %s | line %d | %s -> %s | backup: %s\n" % (
                    today, rel, b["line"], b["target"], b["fix"][3], os.path.relpath(bpath, root)))

    report = build_report(root, today, cfg, over, empty, proposals, skipped_recent, fixed, inbox, idle, len(files), dry_run, duplicates, conflicts, stale, changes)
    path = None
    if not dry_run:
        if cfg["check_changes"]:
            save_snapshot(root, now)
        os.makedirs(os.path.join(root, STATE_DIR), exist_ok=True)
        path = os.path.join(root, STATE_DIR, "report-%s.md" % today)
        n = 2
        while os.path.exists(path):
            path = os.path.join(root, STATE_DIR, "report-%s-%d.md" % (today, n))
            n += 1
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(report)
    return {"report": report, "path": path, "over": over, "empty": empty, "broken": broken,
            "proposals": proposals, "skipped_recent": skipped_recent, "fixed": fixed, "inbox": inbox, "idle": idle,
            "duplicates": duplicates, "conflicts": conflicts, "stale": stale, "changes": changes}


def plural(n, one, many=None):
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def build_report(root, today, cfg, over, empty, proposals, skipped, fixed, inbox, idle, nfiles, dry,
                 duplicates=(), conflicts=(), stale=(), changes=None):
    L = []
    L.append("# Gardener report, %s%s" % (today, " (dry run, nothing changed)" if dry else ""))
    L.append("")
    nbroken = len(proposals) + len(skipped) + len(fixed)
    L.append("Checked %s." % plural(nfiles, "file"))
    if changes is not None:
        if changes["first"]:
            L.append("- Changed since the last run: first run, so tonight is the starting point.")
        else:
            L.append("- Changed since the last run: %s new, %s edited, %s gone." % (
                len(changes["new"]), len(changes["edited"]), len(changes["gone"])))
    mixup = len(duplicates) + len(conflicts) + len(stale)
    L.append("- Old vs new: %s Claude might mix up." % plural(mixup, "thing"))
    L.append("- %s %s." % (plural(len(fixed), "broken link"), "would be fixed" if dry else "fixed tonight (backups saved)"))
    L.append("- %s left for you to decide." % plural(len(proposals) + len(skipped), "broken link"))
    L.append("- %s over the %s-token cap." % (plural(len(over), "file Claude reads", "files Claude reads"), format(cfg["cap"], ",")))
    L.append("- %s." % plural(len(empty), "empty file"))
    L.append("- %s older than %d days." % (plural(len(inbox), "inbox item"), cfg["inbox_days"]))
    L.append("- %s idle for more than %d days." % (plural(len(idle), "project"), cfg["idle_days"]))
    if not (nbroken or over or empty or inbox or idle or mixup or (changes and (changes["new"] or changes["edited"] or changes["gone"]))):
        L.append("")
        L.append("All clear. Nothing to fix and nothing to decide.")
    L.append("")
    L.append("Nothing was deleted. Anything below marked Proposal needs your yes.")
    if changes and not changes["first"] and (changes["new"] or changes["edited"] or changes["gone"]):
        L.append("")
        L.append("## What changed since the last run")
        for title, key in (("New", "new"), ("Edited", "edited"), ("Gone", "gone")):
            items = changes[key]
            if items:
                shown = ", ".join("`%s`" % i for i in items[:10])
                more = " and %d more" % (len(items) - 10) if len(items) > 10 else ""
                L.append("- %s (%d): %s%s" % (title, len(items), shown, more))
        if changes["gone"]:
            L.append("- A file that is gone may be a rename or a move. Links to it show up as broken links below.")
    if fixed:
        L.append("")
        L.append("## %s" % ("Links I would fix" if dry else "Links fixed (moved files, proved by an exact filename match)"))
        for rel, b, bk, _ in fixed:
            L.append("- `%s` line %d: `%s` -> `%s`%s" % (rel, b["line"], b["target"], b["fix"][3],
                     "" if dry else " (backup: `%s`)" % bk))
        if not dry:
            L.append("")
            L.append("To undo any fix, copy the backup file back over the original. Every change is also logged in `%s/fix-log.md`." % STATE_DIR)
    if proposals or skipped:
        L.append("")
        L.append("## Broken links (Proposal)")
        for b in proposals + skipped:
            L.append("- `%s` line %d: `%s`. %s. Proposed fix: %s." % (
                b["file"], b["line"], b["target"], b["why"].capitalize() if b["why"] else "Not fixed",
                "point it at the right file, or remove the link" if not b["fix"] else "re-run after the hour has passed, or without --no-fix"))
    if over:
        L.append("")
        L.append("## Files Claude reads that are too long (Proposal)")
        for rel, tok in sorted(over, key=lambda x: -x[1]):
            L.append("- `%s`: about %s tokens, cap %s. Proposed fix: move the detail into a linked file and keep the top short." % (
                rel, format(tok, ","), format(cfg["cap"], ",")))
    if empty:
        L.append("")
        L.append("## Empty files (Proposal)")
        for rel in empty:
            L.append("- `%s`. Proposed fix: write what it is for in one line, or ask Claude whether to remove it." % rel)
    if inbox:
        L.append("")
        L.append("## Old inbox items (Proposal)")
        for rel, age in inbox:
            L.append("- `%s`: %d days old. Proposed fix: file it where it belongs, or decide to drop it." % (rel, age))
    if idle:
        L.append("")
        L.append("## Idle projects (Proposal)")
        for rel, age in idle:
            L.append("- `%s`: nothing changed for %d days. Proposed fix: write down the next step, or move the whole folder into `archive/` at the top of your notes folder "
                     "(a move, never a delete; links updated after; only with your yes)." % (rel, age))
    day = lambda t: dt.date.fromtimestamp(t).isoformat()
    if duplicates:
        L.append("")
        L.append("## Two versions of the same thing (Proposal)")
        for g in duplicates:
            L.append("")
            L.append("**%s** (%s)" % (g["label"], "; ".join(g["why"])))
            for n, (item, t) in enumerate(g["items"]):
                L.append("- `%s`, last edited %s%s" % (item, day(t), " (newest, probably the live one)" if n == 0 else ""))
            L.append("Proposed fix: keep the newest and move the others into `.gardener/archive/` (a move, never a delete), only with your yes.")
    if conflicts:
        L.append("")
        L.append("## Which one is true? (Proposal)")
        for c in conflicts:
            L.append("")
            L.append("**%s** is said two ways:" % c["label"])
            for e in c["entries"]:
                L.append("- `%s` line %d: \"%s\" (file edited %s%s)" % (
                    e["file"], e["line"], e["raw"][:100], day(e["mtime"]), ", probably current" if e["newest"] else ""))
            L.append("Proposed fix: tell me which is true. I keep that line and move the other into a dated archive note. Nothing changes without your yes.")
    if stale:
        L.append("")
        L.append("## Claude is still pointed at a parked project (Proposal)")
        for b in stale:
            L.append("- `%s` line %d links to `%s`: %s. Proposed fix: move that link into an Archive section so Claude stops treating it as current." % (
                b["file"], b["line"], b["target"], b["why"]))
    L.append("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Tidy-up checks for a folder of notes Claude reads: nightly, weekly or monthly.")
    ap.add_argument("folder", nargs="?", default=".", help="folder to check (default: current folder)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--nightly", action="store_true", help="the nightly check (default)")
    mode.add_argument("--weekly", action="store_true", help="the weekly pass: index, rule files, proposals")
    mode.add_argument("--monthly", action="store_true", help="prepare the monthly review for Claude to judge")
    ap.add_argument("--cap", type=int, default=None, help="token cap for files Claude reads (default 2000)")
    ap.add_argument("--read", action="append", default=[], metavar="PATH_OR_GLOB",
                    help="another file Claude reads every session; repeat for more. CLAUDE.md, AGENTS.md and MEMORY.md are always included")
    ap.add_argument("--dry-run", action="store_true", help="print the report, change and write nothing")
    ap.add_argument("--no-fix", action="store_true", help="report only; change nothing (no link fixes, no index, no rolling)")
    ap.add_argument("--record-yes", action="append", default=[], metavar="PATH",
                    help="the user said yes to moving PATH: archive a project folder, or move a media file, and rewrite links")
    ap.add_argument("--version", action="version", version="gardener " + VERSION)
    a = ap.parse_args(argv)
    if not os.path.isdir(a.folder):
        print("Not a folder: %s" % a.folder, file=sys.stderr)
        return 2
    if a.record_yes:
        import gardener_weekly as W
        code = 0
        for path in a.record_yes:
            r = W.record_yes(a.folder, path, dry_run=a.dry_run)
            print(r["report"])
            if r["report_path"]:
                print("Report saved: %s" % r["report_path"])
            if r["status"] in ("refused", "held"):
                code = 1
        return code
    if a.weekly:
        import gardener_weekly as W
        r = W.run_weekly(a.folder, cap=a.cap, read=a.read, dry_run=a.dry_run, no_fix=a.no_fix)
    elif a.monthly:
        import gardener_monthly as M
        r = M.run_monthly(a.folder, cap=a.cap, read=a.read, dry_run=a.dry_run)
    else:
        r = run(a.folder, cap=a.cap, read=a.read, dry_run=a.dry_run, no_fix=a.no_fix)
    print(r["report"])
    if r["path"]:
        print("Report saved: %s" % r["path"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
