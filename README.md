# Gardener

A Claude Code skill that keeps your Claude's notes tidy while you get on with running your business.

## The problem

If you run an always-on Claude (one that reads your CLAUDE.md, your memory files and your skills before every job), it slowly fills up with old stuff:

- You raised your price, but the old price is still in a second file. Claude quotes the wrong one.
- Your editor left, but their name is still in three places.
- You rewrote a skill and kept the old one "just in case". Claude picks either.
- A file Claude reads every time has grown so long that it costs you money and buries the important lines.
- You moved a file and every link to it broke.
- Pictures, audio and half-finished projects pile up in the same folder Claude reads.

Nobody notices, because nothing crashes. Claude just gets a little worse every week. Gardener is the person who walks through the garden, pulls the weeds and tells you what needs your decision.

## What Gardener does

It works on three rhythms. It writes one short report each time, in plain English, with the counts at the top. It never deletes anything.

**Every night (a free script, no Claude usage)**
- Lists what changed since the last night: new files, edited files, files that disappeared.
- Fixes broken links, but only when it can prove where the file went (the same file name exists exactly once elsewhere). It saves a backup first.
- Flags files Claude reads that have grown too long, empty files, inbox items older than 7 days and projects nobody touched for 14 days.
- Spots "old vs new": two versions of the same skill, a fact said two ways (an old price next to a new one), and links that still point at a parked project. The top of the report says how many things Claude might mix up.

**Every week (a free script, no Claude usage)**
- Rebuilds an index file (`INDEX.md`) that lists every skill and note with a one-line summary, so Claude finds the current version first.
- Trims long rule files (`decisions.md`, `preferences.md`): the oldest entries move under a `## Details` heading, word for word. They still count; they just stop crowding the top.
- Flags a rule that looks replaced but is still listed as live, and two live rules answering the same question.
- Suggests which idle projects to keep or archive.
- Suggests moving stray pictures, audio and video out of your notes into a `media` folder, fixing the links.
- Lists skills you have not used in 60 days, counted from Claude Code's own session logs.
- Warns when one folder holds more than 15 skills.

**Every month (Claude does the thinking, so it uses your Claude plan)**
- The script lines up pairs of notes or skills that say nearly the same thing, and skills you changed in the last 30 days.
- Claude reads each pair and answers "merge" or "keep separate" with one line why, re-checks each changed skill against your current rules, and asks you "which one is true?" about any fact that appears two ways.

## The rules it never breaks

1. It never deletes anything. Not a file, not a line.
2. It backs up a file before changing it, and never overwrites a backup.
3. It stays inside the folder you point it at. It makes no internet calls.
4. It skips any file you edited in the last hour.
5. Moving or archiving anything needs your yes, every time. Only three things happen without one: a link it can prove moved, the index file, and trimming a long rule file (nothing is dropped).

## Install

In your terminal, run this one line:

```
git clone https://github.com/Liamrjohnston/gardener-skill gardener-skill && bash gardener-skill/install.sh
```

Or paste the repo link into Claude Code and say "install this skill". You can also download the zip, open Terminal inside the folder and run `bash install.sh`.

It copies the skill into `~/.claude/skills` and asks before replacing anything (your old copy is moved aside, never deleted). Then start a new Claude Code session and type `/gardener`. Or paste the folder into Claude Code and say "install this skill".

You need Python 3 (already on a Mac). Nothing else to install.

## Your first dry run

A dry run shows you the report and changes nothing at all. Do this first.

```
python3 ~/.claude/skills/gardener/scripts/gardener.py "/path/to/your/notes" --dry-run
python3 ~/.claude/skills/gardener/scripts/gardener.py "/path/to/your/notes" --weekly --dry-run
python3 ~/.claude/skills/gardener/scripts/gardener.py "/path/to/your/notes" --monthly --dry-run
```

Or in Claude Code, type `/gardener` in your notes folder and say "dry run". Read the top of each report. The counts tell you how much is waiting. When you are happy, run the same lines without `--dry-run` and the report is saved in the `.gardener` folder inside your notes.

Useful extras: `--no-fix` (report only, change nothing), `--cap 3000` (change the length limit), `--read "rules/*.md"` (tell it about other files Claude reads every session).

## Saying yes to a move

When the weekly report suggests archiving a project or moving a picture, it shows the exact line to run. Run it only when you agree:

```
python3 ~/.claude/skills/gardener/scripts/gardener.py "/path/to/your/notes" --record-yes "projects/old-webinar"
```

The folder moves into `archive/`, every link to it is rewritten, and the report tells you how many links were broken before and after. Add `--dry-run` to see the plan first.

## Settings

Put a file called `.gardener.json` at the top of your notes folder. Every line is optional.

```
{
  "cap": 2000,
  "idle_days": 14,
  "index_name": "INDEX.md",
  "rule_files": ["decisions.md", "preferences.md"],
  "media_folder": "media",
  "archive_folder": "archive",
  "unused_skill_days": 60,
  "skills_per_folder": 15,
  "check_media": false
}
```

Any check can be turned off by setting its `check_...` name to `false`. The full list is in `gardener/SKILL.md`.

## Switch on the schedule

Everything ships off. Nothing runs until you set it up, and you should only add a line you understand.

**It needs a computer that is switched on at those times:** a Mac mini, an always-on desktop, or a cloud server (VPS). A laptop that is asleep or closed skips the run.

**cron (Mac or Linux).** Run `crontab -e` and add the lines you want:

```
# every night at 2:00, free
0 2 * * * python3 "$HOME/.claude/skills/gardener/scripts/gardener.py" "/full/path/to/your/notes" --nightly >/dev/null 2>&1

# every Sunday at 18:00, free
0 18 * * 0 python3 "$HOME/.claude/skills/gardener/scripts/gardener.py" "/full/path/to/your/notes" --weekly >/dev/null 2>&1

# first Sunday of the month at 19:00, uses your Claude plan (find the path with: which claude)
0 19 * * 0 [ "$(date +\%d)" -le 7 ] && /full/path/to/claude -p "/gardener monthly on /full/path/to/your/notes" >/dev/null 2>&1
```

The monthly run is unattended, so Claude writes its answers into the report and applies nothing. You read the report and say yes to what you want.

**launchd (Mac).** Save this as `~/Library/LaunchAgents/local.gardener.nightly.plist`, replace YOUR_HOME with your home folder (run `echo $HOME` to see it) and change the folder path, then run `launchctl load ~/Library/LaunchAgents/local.gardener.nightly.plist`. For the weekly one, copy it, change the label, add `--weekly` after the folder path, and add `<key>Weekday</key><integer>0</integer>` with `Hour` 18 inside the calendar interval. To switch one off, run `launchctl unload` on the same file.

```
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.gardener.nightly</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string>
    <string>YOUR_HOME/.claude/skills/gardener/scripts/gardener.py</string>
    <string>/full/path/to/your/notes</string>
    <string>--nightly</string>
  </array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>2</integer><key>Minute</key><integer>0</integer></dict>
</dict></plist>
```

**Claude Code scheduled task.** You can also ask Claude Code to set up a scheduled task that runs `/gardener monthly on your-folder` once a month. Check that the task is the one you asked for before you accept it.

If you ask Claude to set up any of these, it shows you the exact line first and waits for your yes.

## Undo

- **A fixed link or a rewritten file:** every changed file has a copy in `.gardener/backups/<date-time>/`. Copy it back over the original. `.gardener/fix-log.md` lists every change.
- **A moved project or media file:** move it back to where it was (`.gardener/moves.md` says where from and to), then copy the backed-up notes over the rewritten ones.
- **A rolled rule file:** copy the backup back, or just leave it. Nothing in it was dropped.
- **The index file:** it is rebuilt from scratch each week, so there is nothing to undo.
- **To see exactly what happened:** open the `.gardener` folder. Gardener only ever adds files there.

## Limits

The length count is an estimate (characters divided by four), close enough to catch files that are far too long. The fact check only sees lines written as `Label: value`; Claude covers the rest in the monthly pass. Gardener cannot know which version is true, so it always asks you. It checks `.md` links only. The unused-skills check needs Claude Code's session logs on the same computer; without them it says so and skips that check.

MIT licence.
