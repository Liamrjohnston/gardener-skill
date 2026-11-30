---
name: gardener
description: Keep a folder of notes that Claude reads (CLAUDE.md, memory files, an Obsidian vault, project docs) tidy, in three rhythms. Nightly (free script): what changed since the last run, broken links, over-long files, empty files, old inbox items, idle projects, and old-vs-new problems (duplicate versions, facts said two ways, links to parked projects). Weekly (free script): rebuilds an index so Claude finds the current version first, rolls long rule files, flags replaced or doubled-up rules, proposes archiving idle projects and moving stray media, finds skills not used in 60 days and folders with too many skills. Monthly (script prepares, Claude judges): note and skill pairs to merge or keep, changed skills to re-check, and a Which one is true? pass. Fixes only provable moved links and rolled rule files, with a backup; every move or archive needs the user's yes; never deletes. Use when the user says gardener, tidy my notes, check my CLAUDE.md, find broken links, monthly review of my skills, or asks to set up the nightly, weekly or monthly check.
version: 2.0.0
---

# Gardener

Claude reads your notes before every job. When those files grow too long, link to pages that moved, sit empty, or keep an old price next to the new one, Claude works from old or missing pages. Gardener checks the folder on three rhythms, writes one short dated report each time, and changes only what it can prove is safe.

## Rules that never bend

1. **Never delete.** Not a file, not a line. Anything that needs removing is a proposal the user answers yes or no to.
2. **Back up first.** Before a file is changed, a copy goes to `.gardener/backups/<date-time>/` inside the folder, and the change is logged in `.gardener/`. Backups are never overwritten.
3. **Stay inside the folder.** Nothing outside it is written or moved. The scripts make no network calls. The weekly script only reads Claude Code's own session logs (`~/.claude/projects`), and never writes there.
4. **Skip files edited in the last hour.** The user may be mid-edit.
5. **Only these changes happen without a fresh yes:** a link rewritten because its file provably moved (the filename exists exactly once elsewhere), the weekly index file, and rolling a long rule file (older entries move word for word under `## Details`, still live). Everything else is a proposal.
6. **A move or an archive needs the user's yes on that exact item.** Then, and only then, run `--record-yes PATH`. A general "go ahead" is not a yes for a list you have not shown.

## Run it

The scripts sit next to this file. Run them on the folder the user means (default: the current project):

```
python3 ~/.claude/skills/gardener/scripts/gardener.py "<folder>"             # nightly (the default)
python3 ~/.claude/skills/gardener/scripts/gardener.py "<folder>" --weekly
python3 ~/.claude/skills/gardener/scripts/gardener.py "<folder>" --monthly
```

Options for any rhythm:

- `--dry-run` prints the report and changes nothing. Offer this first if the user seems nervous.
- `--no-fix` reports only. No link is rewritten, no index written, no rule file rolled.
- `--cap 3000` changes the token cap for files Claude reads (default 2,000 estimated tokens, about 4 characters each).
- `--read "rules/*.md"` adds files Claude reads every session. `CLAUDE.md`, `AGENTS.md` and `MEMORY.md` are always checked.
- `--record-yes PATH` records the user's yes to moving one thing (see "Moves" below).

Settings can live in `.gardener.json` at the top of the folder. Every key is optional, and a bad value is ignored, never fatal:

```
{"cap": 2000, "read": ["rules/*.md"], "inbox_days": 7, "idle_days": 14,
 "index_name": "INDEX.md", "rule_files": ["decisions.md", "preferences.md"], "rule_cap": 2000,
 "media_folder": "media", "archive_folder": "archive", "unused_skill_days": 60,
 "claude_logs": "~/.claude/projects", "skills_per_folder": 15,
 "merge_overlap": 0.5, "max_pairs": 15, "changed_skill_days": 30}
```

To switch a check off, set it to `false`: `check_changes`, `check_links`, `check_size`, `check_empty`, `check_inbox`, `check_idle`, `check_duplicates`, `check_conflicts`, `check_stale_pointers` (nightly); `check_index`, `check_rules`, `check_replaced`, `check_same_question`, `check_idle_archive`, `check_media`, `check_unused_skills`, `check_skill_count` (weekly); `check_merge_pairs`, `check_changed_skills` (monthly).

If the user types `/gardener weekly on <folder>` or `/gardener monthly on <folder>`, run that rhythm on that folder. With no rhythm named, run the nightly check.

If Claude Code runs from a different folder than the notes, pass the notes folder explicitly.

## What each rhythm does

**Nightly** (script, free). What changed since the last run (new, edited, gone files), broken links, files Claude reads that are over the cap, empty files, inbox items older than 7 days, projects idle for 14 days, and the old-vs-new checks below. Fixes only provable moved links. Report: `.gardener/report-<date>.md`.

**Weekly** (script, free). Report: `.gardener/weekly-<date>.md`.

- Rebuilds the index file (default `INDEX.md`): every folder, skill and note with its one-line summary, older copies labelled, so Claude finds the current version first. Rewritten only if it changed. A file with that name that Gardener did not write is never touched.
- Rolls rule files (`decisions.md`, `preferences.md` by default) that are over the cap: the oldest top entries move, word for word, to the head of a `## Details` section. They stay live and are never put below `## Superseded`.
- Flags an entry that looks replaced but still sits above the `## Superseded` line, and two live entries answering the same question.
- Idle projects (14 days or more): proposes keep or archive.
- Stray pictures, audio and video inside the notes folder: proposes moving them to the media folder, links rewritten.
- Skills not used in 60 days, counted from Claude Code's own session logs (Skill tool calls and `/skill-name` commands). If the logs are missing, the report says so and skips this check. Skills newer than the window are not judged.
- More than 15 skills in one folder: proposes a merge.

**Monthly** (the script prepares, Claude judges). Report: `.gardener/monthly-<year-month>.md`. The script lists pairs of notes and pairs of skills with a lot of the same words, skills changed in the last 30 days, and the files Claude reads every session. Then Claude does the judging, see "Monthly: what Claude does".

## What to do after a nightly or weekly run

1. Read the report it printed (also saved in `.gardener/`).
2. Tell the user, in plain English, the counts first (how many things were fixed, how many need a decision), then the two or three that matter most.
3. For each proposal, say what you would do in one sentence and ask. For a file over the cap, offer to move the detail into a linked file and keep the top short, showing the exact split first.
4. Never apply a proposal without a yes on that item.

## Old vs new

Your always-on Claude gets worse over time when old information sits next to new. The nightly script catches the obvious cases and only reports them:

- **Two versions of the same thing** (for example `hook-writer` and `hook-writer-v2`). Proposal: keep the newest, move the others into `.gardener/archive/`.
- **A fact said two ways** in files Claude reads every session (`Offer: $2,000` in CLAUDE.md, `Offer: $3,500` in a memory file). Proposal: ask which is true.
- **A link still pointing at a parked project** or an archive folder. Proposal: move that link into an Archive section.

The weekly script adds the same idea for rule files: a replaced-looking entry above `## Superseded`, and two live entries on one question.

After a script runs, also read the always-read files yourself (CLAUDE.md, AGENTS.md, MEMORY.md, the `memory/` folder, any `--read` files). List anything the script missed where the same fact is said two different ways: an old price next to a new one, a client or team member who left, an offer that changed, two rules that disagree, two skills for the same job. Ask each one as a "Which one is true?" question, quoting both lines with their file and date.

- Never edit a fact without a yes on that item.
- On a yes, keep the true line. Move the old one into a dated archive note (for example `.gardener/archive/2026-11-30-offer.md`), with a backup first. Never delete it.

## Moves (only on a yes)

When the user says yes to archiving a project or moving a media file, run:

```
python3 ~/.claude/skills/gardener/scripts/gardener.py "<folder>" --record-yes "projects/old-webinar"
python3 ~/.claude/skills/gardener/scripts/gardener.py "<folder>" --record-yes "notes/photo.png"
```

A project folder moves into `archive/` (the name can be changed with `archive_folder`). A picture, audio or video file moves into `media/`. Every link to the moved things is rewritten, links inside the moved folder are rewritten too, and the report gives the broken-link count before and after. Backups of every rewritten note are kept. It refuses, and changes nothing, if the path is outside the folder, a link, already archived, or the new name is taken. It holds back if anything involved was edited in the last hour; run the same command again later. Add `--dry-run` to see the plan first. To undo a move, move the folder or file back and copy the backed-up notes over the rewritten ones. Every move is logged in `.gardener/moves.md`, every yes in `.gardener/yes-log.md`.

## Monthly: what Claude does

Run `gardener.py "<folder>" --monthly`, read the report it writes, then:

1. **Pairs.** Read both files in each pair. Answer `MERGE` or `KEEP SEPARATE` with one line why. For MERGE, name the merged skill or note and say which steps come from which file.
2. **Changed skills.** Re-check each skill changed in the last 30 days against the current rules (the always-read files and rule files). Answer `no conflict`, or quote the rule that disagrees.
3. **Which one is true?** Read every always-read file in the report. List any fact said two ways, including the ones the script already caught. Quote both lines with file and date.
4. Write the answers at the bottom of the monthly report under `## Claude's answers`. Change nothing else.
5. Tell the user the counts first, then the few that matter. Nothing is applied without a yes on that item, with a backup first.

When run unattended (`claude -p`), stop after step 4. There is nobody to say yes, so apply nothing; the user answers next time they open Claude Code.

## Set up the schedule (only if the user asks)

Everything ships off. Show these options from the README and let the user pick. **Never add a cron entry, plist or scheduled task without the user saying yes to that exact line and folder.**

- Nightly, 2:00 (script only, free): `0 2 * * * python3 "$HOME/.claude/skills/gardener/scripts/gardener.py" "/full/path/to/notes" --nightly >/dev/null 2>&1`
- Weekly, Sunday 18:00 (script only, free): `0 18 * * 0 python3 "$HOME/.claude/skills/gardener/scripts/gardener.py" "/full/path/to/notes" --weekly >/dev/null 2>&1`
- Monthly (uses the user's Claude plan, because Claude does the judging): `claude -p "/gardener monthly on /full/path/to/notes"`, started from cron on the first Sunday at 19:00 (cron cannot say "first Sunday" alone, so the line checks the date): `0 19 * * 0 [ "$(date +\%d)" -le 7 ] && /full/path/to/claude -p "/gardener monthly on /full/path/to/notes" >/dev/null 2>&1`. Find the full path with `which claude`. Or set it up as a Claude Code scheduled task instead.
- macOS launchd works for the first two; the README has a ready plist.

All of these need a computer that is switched on at those times: a Mac mini, an always-on desktop, or a cloud server (VPS). A laptop that is asleep or closed skips the run. Say this plainly when offering the schedule.
