#!/usr/bin/env python3
"""Gardener, monthly pass: the script PREPARES, Claude JUDGES. Normally `gardener.py FOLDER --monthly`.

The script is free and uses no model. It writes one report that lists:
  - pairs of notes, and pairs of skills, whose words overlap a lot (merge candidates)
  - skills changed in the last 30 days (each to re-check against the current rules)
  - the files Claude reads every session, with any fact the script already caught said two ways
  - the exact steps Claude then follows: read each pair and answer MERGE or KEEP SEPARATE with one
    line why, re-check each changed skill, and run the "Which one is true?" pass.
It changes nothing except its own report. Claude applies nothing without the user's yes.
"""
import collections
import datetime as dt
import os
import re
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener as G  # noqa: E402

STOP = set("the a an and or of to for in on with from by is are be it its this that use when your you not only "
           "after before into any every each one two all new run make get our we his her their them they then than "
           "can will should must does has have was were been if as at so but also just about".split())
MIN_WORDS = 12
MAX_FILES = 1500


def words(text):
    def drop_keys(m):
        head = re.sub(r"^(name|version)\s*:.*$", "", m.group(0), flags=re.M)
        return re.sub(r"^(description|summary)\s*:", "", head, flags=re.M)
    text = re.sub(r"^---\s*\n.*?\n---", drop_keys, text or "", flags=re.S)
    return {w for w in re.findall(r"[a-z][a-z0-9'-]+", text.lower()) if len(w) > 2 and w not in STOP}


def pair_is_dated_series(a, b):
    ka = G.strip_markers(os.path.splitext(os.path.basename(a))[0])
    kb = G.strip_markers(os.path.splitext(os.path.basename(b))[0])
    return ka[0] == kb[0] and ka[1] == {"date"} and kb[1] == {"date"}


def overlap_pairs(root, files, texts, cfg):
    """Pairs of skills and pairs of notes whose words overlap at least cfg["merge_overlap"] (Jaccard)."""
    skills = G.find_skill_dirs(files)
    skill_files = set(skills.values())
    in_skill = lambda rel: any(rel.startswith(d + os.sep) for d in skills if d != ".")
    items = []
    for rel in files:
        if not rel.lower().endswith((".md", ".markdown")) or G.in_old_dir(rel) or rel == cfg["index_name"]:
            continue
        if os.path.basename(rel).casefold() in ("readme.md", "index.md"):
            continue
        if in_skill(rel) and rel not in skill_files:
            continue
        w = words(texts.get(rel))
        if len(w) >= MIN_WORDS:
            items.append(("skill" if rel in skill_files else "note", rel, w))
    truncated = 0
    if len(items) > MAX_FILES:
        items.sort(key=lambda i: -os.path.getmtime(os.path.join(root, i[1])))
        truncated = len(items) - MAX_FILES
        items = items[:MAX_FILES]
    thr = cfg["merge_overlap"]
    out = []
    for kind in ("skill", "note"):
        group = sorted((i for i in items if i[0] == kind), key=lambda i: len(i[2]))
        for x in range(len(group)):
            _, ra, wa = group[x]
            for y in range(x + 1, len(group)):
                _, rb, wb = group[y]
                if len(wa) / len(wb) < thr:
                    break  # sorted by size: no later (bigger) file can reach the threshold either
                inter = len(wa & wb)
                score = inter / len(wa | wb)
                if score >= thr and not pair_is_dated_series(ra, rb):
                    out.append({"kind": kind, "a": ra, "b": rb, "score": score, "shared": sorted(wa & wb)})
    out.sort(key=lambda p: (-p["score"], p["a"], p["b"]))
    return out, truncated


def changed_skills(root, files, texts, cfg, now):
    since = now - cfg["changed_skill_days"] * 86400
    out = []
    for d, rel in sorted(G.find_skill_dirs(files).items()):
        newest, which = 0, None
        for f in files:
            if d == "." or f.startswith(d + os.sep):
                t = os.path.getmtime(os.path.join(root, f))
                if t > newest:
                    newest, which = t, f
        if newest >= since:
            out.append({"skill": G.skill_label(d, texts.get(rel) or ""), "folder": d, "when": dt.date.fromtimestamp(newest).isoformat(),
                        "file": which, "skill_file": rel})
    out.sort(key=lambda s: (s["when"], s["skill"]), reverse=True)
    return out


def always_read_files(root, files, patterns):
    out = []
    for rel in sorted(files):
        if G.is_always_read(rel, patterns):
            out.append((rel, G.est_tokens(G.read_text(os.path.join(root, rel)) or "")))
    return out


def plural(n, one, many=None):
    return "%d %s" % (n, one if n == 1 else (many or one + "s"))


def run_monthly(root, cap=None, read=None, dry_run=False, now=None):
    root = os.path.realpath(root)
    cfg = G.load_config(root)
    if cap is not None:
        cfg["cap"] = cap
    patterns = list(G.DEFAULT_READ) + list(cfg["read"]) + list(read or [])
    now = time.time() if now is None else now
    today = dt.date.fromtimestamp(now).isoformat()
    files = G.scan_files(root)
    texts = {rel: G.read_text(os.path.join(root, rel)) for rel in files if rel.lower().endswith(G.TEXT_EXT)}

    pairs, truncated = overlap_pairs(root, files, texts, cfg) if cfg["check_merge_pairs"] else ([], 0)
    changed = changed_skills(root, files, texts, cfg, now) if cfg["check_changed_skills"] else []
    always = always_read_files(root, files, patterns)
    conflicts = G.find_conflicts(root, files, texts, patterns) if cfg["check_conflicts"] else []
    dupes = G.find_duplicates(root, files, texts) if cfg["check_duplicates"] else []
    res = {"pairs": pairs, "truncated": truncated, "changed": changed, "always": always, "conflicts": conflicts,
           "duplicates": dupes, "path": None, "nfiles": len(files)}
    res["report"] = build_monthly_report(root, today, cfg, res, dry_run)
    if not dry_run:
        folder = os.path.join(root, G.STATE_DIR)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "monthly-%s.md" % today[:7])
        n = 2
        while os.path.exists(path):
            path = os.path.join(folder, "monthly-%s-%d.md" % (today[:7], n))
            n += 1
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(res["report"])
        res["path"] = path
    return res


def build_monthly_report(root, today, cfg, r, dry):
    day = lambda rel: dt.date.fromtimestamp(os.path.getmtime(os.path.join(root, rel))).isoformat()
    shown = r["pairs"][:cfg["max_pairs"]]
    mixup = len(r["pairs"]) + len(r["conflicts"]) + len(r["duplicates"])
    L = ["# Gardener monthly report, %s%s" % (today, " (dry run, nothing changed)" if dry else ""), "",
         "Checked %s. This is the preparation. Claude does the judging below." % plural(r["nfiles"], "file"),
         "- Old vs new: %s Claude might mix up." % plural(mixup, "thing"),
         "- %s of notes or skills that overlap a lot, to answer merge or keep separate." % plural(len(r["pairs"]), "pair"),
         "- %s changed in the last %d days, to re-check against the current rules." % (plural(len(r["changed"]), "skill"), cfg["changed_skill_days"]),
         "- %s Claude reads every session, for the Which one is true? pass." % plural(len(r["always"]), "file"),
         "", "Nothing was deleted or changed. Claude applies nothing without your yes."]

    L += ["", "## 1. Pairs to judge: merge or keep separate"]
    if shown:
        for n, p in enumerate(shown, 1):
            L += ["", "**Pair %d, %s, %d%% the same words**" % (n, "two skills" if p["kind"] == "skill" else "two notes", round(p["score"] * 100)),
                  "- `%s`, last edited %s" % (p["a"], day(p["a"])),
                  "- `%s`, last edited %s" % (p["b"], day(p["b"])),
                  "- Words they share: %s" % ", ".join(p["shared"][:8]),
                  "- Claude's answer: (merge or keep separate, with one line why)"]
        if len(r["pairs"]) > len(shown):
            L += ["", "%d more pairs scored lower and are not shown." % (len(r["pairs"]) - len(shown))]
    else:
        L += ["", "No pair overlaps enough to judge. Nothing to do here."]
    if r["truncated"]:
        L += ["", "Only the %d most recently edited files were compared; %d older files were not." % (MAX_FILES, r["truncated"])]

    L += ["", "## 2. Skills changed in the last %d days: re-check each one" % cfg["changed_skill_days"]]
    if r["changed"]:
        for c in r["changed"]:
            what = "" if c["file"] == c["skill_file"] else " (file changed: `%s`)" % c["file"].replace(os.sep, "/")
            L.append("- `%s` (`%s`), changed %s%s" % (c["skill"], c["skill_file"].replace(os.sep, "/"), c["when"], what))
        L += ["", "For each: read the skill, then read the files in section 3. Say whether any rule in the skill contradicts a current rule, a price, a name or another skill. If nothing conflicts, say `no conflict`."]
    else:
        L += ["", "No skill changed in this window."]

    L += ["", "## 3. Which one is true? Files Claude reads every session"]
    if r["always"]:
        for rel, tok in r["always"]:
            L.append("- `%s` (about %s tokens)" % (rel.replace(os.sep, "/"), format(tok, ",")))
    else:
        L += ["", "No always-read files found (CLAUDE.md, AGENTS.md, MEMORY.md, a memory/ folder, or files named in .gardener.json)."]
    if r["conflicts"]:
        L += ["", "The script already caught these facts said two ways:"]
        for c in r["conflicts"]:
            vals = "; ".join("`%s` line %d: \"%s\"%s" % (e["file"], e["line"], e["raw"][:80], " (newest file)" if e["newest"] else "") for e in c["entries"])
            L.append("- **%s**: %s" % (c["label"], vals))
    if r["duplicates"]:
        L += ["", "The script also found two versions of the same thing:"]
        for g in r["duplicates"]:
            L.append("- **%s**: %s" % (g["label"], ", ".join("`%s`" % i for i, _ in g["items"])))

    L += ["", "## What Claude does next",
          "1. Read both files in each pair from section 1. Write `MERGE` or `KEEP SEPARATE` and one line why. For MERGE, name the merged skill or note and say which steps come from which file.",
          "2. Re-check each skill in section 2 against the current rules. Write `no conflict` or quote the rule that disagrees.",
          "3. Read every file in section 3 and list any fact said two ways that the script missed (an old price next to a new one, a person who left, two rules that disagree, two skills for one job). Ask each as a Which one is true? question, quoting both lines with file and date.",
          "4. Write the answers under a heading `## Claude's answers` at the bottom of this report. Change nothing else. Tell the user the counts first, then the two or three that matter most.",
          "5. Apply a merge, a rule change or an archive only after the user says yes to that item, with a backup copy first.", ""]
    return "\n".join(L)
