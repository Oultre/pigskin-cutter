# Pigskin Cutter — Coaches Guide

A friendly walkthrough for getting clips out of your game film. No computer
background needed. You can't break anything by clicking around, so explore freely.

> The same guide is built into the app — from the home screen, click
> **Coaches Guide** at the bottom.

---

## What this does

You give it game film and a list of plays. It hands you back short clips of just
the plays you want — 3rd & longs, red zone, a certain formation, whatever — so you
never scrub through hours of tape again.

Everything runs on your own computer. Your film is never uploaded anywhere, and
your original film is never changed — the app only makes new clip files.

---

## The home screen: pick what you're doing

When the app opens you get six big cards. Click one to start; the logo up top
always brings you back home.

- **Clip Cutter** — find plays and make clips. This is where you'll spend most of your time.
- **Auto Detect** — let the app find the plays for you.
- **Data Grab** — pull the official play-by-play for an NFL or college game.
- **Build Reel** — string a bunch of plays into one highlight video.
- **Film Library** — add a game and see what's loaded.
- **Scout Room** — your plays as a sheet, and run/pass tendencies.

Underneath those, two more links: **Chart a Game** and **Coaches Guide**.

Up in the top corner are a **light/dark switch** and a **gear** for Settings.

---

## 1. Clip Cutter — finding the plays you want

Every play shows as a little thumbnail, like a contact sheet.

Along the top is a row of **Suggested cuts** — one-click filters like *3rd & Long*,
*Explosive*, *Touchdowns*, *Pass* / *Run*. Click one and the grid narrows to just
those plays, with a count.

Want something more specific?

1. Click **Advanced filter**.
2. Add a rule, e.g. *down is 3*.
3. Add another for *distance is 7 or more*.
4. Click **Apply**.

Made a search you'll reuse? **Save as preset** puts it in your own row of suggested
cuts. Presets can be imported and exported to share with another coach or move to
your other computer.

Each play remembers where it came from. A play the computer guessed carries an
**OCR** or **CHECK** badge instead of **MATCHED** — tick **confirmed only** in the
filter to leave the guesses out. If you've run the alignment check (below), the
**✓ Verified only** chip shows just the plays whose down & distance were confirmed
against the video.

## 2. Watching a play and fixing the trim

Click any play in the grid to open it on the right.

- The video jumps to that play — play it, scrub it, look it over.
- If a clip starts a touch too early or late, nudge the **start** / **end** with the
  −0.5 / −0.1 / +0.1 / +0.5 buttons, or hit **= here** to snap the point to wherever
  the video is paused.
- Changes save automatically.
- **Edit details** opens the play's info — down, distance, hash, personnel, formation,
  play type, result, gain — with one-click buttons for the common answers.
- **Clip name** renames just that clip. A named clip exports under that name instead of
  the numbered one, without you touching any template.
- **Fill from previous play** works the details out from the snap before it. That's how
  you chart a game Auto Detect split into cuts but left blank — walk the grid, hit it on
  each play, and correct only what's unusual.

You can also drive this panel with a game controller — see §7.

## 3. Making your clips (and sizing them for social)

In the **Export clips** box on the left:

1. Enter an **output folder** — where the clips get saved on your computer. (Set a
   default once in Settings and it fills in for you.)
2. Pick a **size**. Leave it on *Original* for Hudl, or choose a social size:
   widescreen for YouTube/Hudl/X, square or 4:5 for an Instagram feed, or
   **Vertical** for Reels, TikTok, Shorts and Snapchat.
3. Optional: add a **logo** image to stamp your school's mark on each clip.
   (Branded clips take a little longer, since each one is re-made.)
4. Click **Dry run** first — it shows exactly what it will make, without writing
   anything.
5. Happy? Click **Cut clips**. They land in your folder.

Your original film is never touched — clips are always brand-new files.

## 4. Build Reel — one highlight video

In Clip Cutter, click the little circle on each play you want (a checkmark appears),
then hit **Build reel from selection**. Give it a title, pick a size (go **Vertical**
for a phone), and it stitches those plays into a single video with the down & distance
burned onto each one. It saves into a **reels** folder inside your library.

## 5. Auto Detect — let the app find the plays

Four boxes; which you use depends on your film.

**Broadcast — read the game clock.** For a TV-broadcast game, this reads the on-screen
game clock and lines your imported play-by-play up with the video, so you don't tag
anything. It needs the play-by-play imported first (see Data Grab) and a visible clock
in the picture. Takes several minutes — once it gets going it tells you roughly how much
time is left.

**All-22 & coaches film — detect scene cuts.** On All-22 and end-zone film every play
is its own camera cut, so no game clock is needed — this splits the film at those cuts
into individual plays. If it misses cuts, set **sensitivity** to high; if it finds too
many, set it to low.

**All-22 — give the detected plays their play data.** Scene detect finds *where* each
play is, but not *what* it was. If you've imported that game's play-by-play (see Data
Grab), this pairs the two in game order — 1st cut to 1st play — so your All-22 cuts get
real down, distance and result.

Click **Preview** first. It tells you whether the two sides actually line up, and shows
the first dozen pairings so you can eyeball them. Two knobs for when they don't:

- **no kicks/punts** — coaches copies usually don't include kickoffs, punts, field goals
  or PATs, but the official play list does. Tick this to leave them out.
- **skip first** — if the film opens on a title card or warm-ups that the detector counted
  as a play, everything shifts by one. Raise this until the preview lines up.

If the counts differ, the app says so rather than quietly matching the wrong plays.

**Check the alignment against the video.** Auto-align places plays *approximately*.
This reads each placed play's down & distance back off the video and compares it to the
play-by-play, marking every play **Verified**, **Review**, or **Unchecked**. Run it
after an auto-align, then use **✓ Verified only** in Clip Cutter — cut those with
confidence and eyeball the rest.

## 6. Data Grab — official play-by-play

Pulls the official play list for a game so you don't have to chart it. Pick **College** or
**NFL** at the top, find your game, and it fills in every play's down, distance, and result.

**College.** Type the school's athletics website (like *minesathletics.com*) and the
season, click **Find games**, and pick your game. Works for most college programs, because
their athletics sites all run on the same platform (Sidearm). It does **not** work for
high-school sites — if your school isn't found, you can still paste a box-score link
directly.

**NFL.** Type a team abbreviation (*KC*, *PHI*, *SF*) and the season, then pick the game.
Every NFL game back to 1999 is available, from the public nflverse data set. The first
game you import from a season downloads that season (about 18 MB, a minute or two) — after
that every other game in that season is instant and works with no internet.

NFL play-by-play carries a game clock on **every play**, where the college feed only marks
the start of each drive. So on NFL broadcast film, Auto Detect places plays noticeably
more precisely.

The plays come in without cut times — run **Auto Detect** to line them up on the video.

## 7. Charting a Game by Hand, and using a controller

No breakdown or play-by-play for a game? Watch it once and mark the plays. From the home
screen click **Chart a Game** and pick the film.

| Keyboard | Does |
|---|---|
| `Space` | play / pause |
| `←` `→` | back / forward 1 second (hold `Shift` for 5) — **hold the key and it speeds up** |
| `,` `.` | step one frame |
| `I` / `O` | mark the start / end of a play |
| `1`–`4` | set the down |
| `L` `M` `R` | set the hash |
| `Enter` | save the play and move on |
| `Z` | undo the last play |
| `Esc` | clear |

Fill in distance / formation / etc. as you go — they save with the play.

### Game controller

An **Xbox** or **PlayStation 5** controller works in two places: **Chart a Game**
and the **watch and trim** panel in Clip Cutter. Plug it in (USB or Bluetooth) and
**press any button** — the app can't see a controller until you do, which is why it says
"press a button to connect" until then. Once it wakes up, a **button guide appears on
screen** using the labels for your controller (✕ ○ ▢ △ for PlayStation, A B X Y for
Xbox). With no controller connected, no guide appears.

Tagging (Xbox labels, PlayStation in parentheses):

| Button | Does |
|---|---|
| `A` (`✕`) | mark play start |
| `B` (`○`) | mark play end |
| `X` (`▢`) | save the play and move on |
| `Y` (`△`) | clear |
| `LB` / `RB` (`L1` / `R1`) | jump back / forward 1 second |
| D-pad `←` `→` | jump 5 seconds |
| D-pad `↑` `↓` | set the down |
| **Left stick** | **scrub — lean gently to creep, push to fly** |
| `LT` (`L2`) | hold while scrubbing to go much faster |
| `RT` (`R2`) | snapshot the frame on screen |
| `Start` (`Options`) | play / pause |
| `Back` (`Create`) | undo the last play |

Watching and trimming in Clip Cutter:

| Button | Does |
|---|---|
| `Start` (`Options`) | play / pause |
| `LB` / `RB` (`L1` / `R1`) | jump 1 second |
| D-pad `←` `→` | jump 5 seconds |
| **Left stick** | **scrub — lean gently to creep, push to fly** |
| `LT` (`L2`) | hold while scrubbing to go much faster |
| `A` (`✕`) | set the start at the playhead |
| `B` (`○`) | set the end at the playhead |
| `X` / `Y` (`▢` / `△`) | trim the tail by a tenth of a second |

**The left stick is the good part.** Fixed jumps get you near a play; the stick gets you
on the snap. Barely off centre and the film creeps by slower than real time, so you can
find the exact frame; push it all the way and you cross a quarter in seconds. A readout on
screen tells you how fast you're going.

Each screen wakes the controller separately — if you switch screens and the guide is
missing, just press a button again.

## 8. Scout Room — the sheet and the tendencies

Everything you log ends up here, two ways.

**Scout sheet** is the spreadsheet view: one row per play, one column per thing you
recorded. Click a column heading to sort by it, and click any cell to fix a value right
there — it saves as you go. **Export CSV** or **Export Excel** writes the whole sheet out
for the rest of your staff; it lands in an **exports** folder in your library and the app
tells you the exact path.

**Tendencies** turns those same plays into what an opponent likes to do. Pick a breakdown —
*down*, *distance*, *hash*, *formation*, *personnel*, *quarter*, *possession* — and you get
the run/pass split for each, with the play count beside it.

Only scrimmage snaps are counted. A punt or a kickoff tells you nothing about what an
offense likes to call, so those are left out of the percentages entirely rather than
quietly watering them down.

Use the film box at the top to look at one game or all of them at once.

### Snapshots while you tag

In **Chart a Game**, press `C` (or **RT** / **R2** on a controller, or the
**Snapshot** button) to grab the frame on screen — a full-size still, saved into a
**snapshots** folder in your library. If you've just saved a play, the snapshot is pinned
to it, so a formation picture rides along with that play's row in the scout sheet.

## 9. Film Library — adding a game

Click **Add film**, then **Browse** to your game file (or drag it onto the window). If
the film lives somewhere else on your computer, the app copies it into your library for
you — you'll see a progress bar. Pick the film type (broadcast, All-22, Hudl, drone) and
click **Add film**.

## 10. Settings

The gear up top, next to the light/dark switch.

- **Where things are saved** — a default folder for clips and one for reels. Set them
  once and they fill in every time; you can still pick something else at export.
- **Your film library** — the folder holding your games and index. **Switch…** opens a
  different library, or point it at an empty folder to start a fresh one.
- **Speed — hardware encoding** — shows which graphics chip is doing the work. The app
  runs a real one-second test encode on each one, because a card can be listed and still
  not work, then remembers the answer for that computer. If none pass, clips are cut on
  the processor — everything still works, exports just take longer.
- **Appearance** — the app starts dark; flip it to light here and it remembers.

## 11. Running it from a USB stick

The app can keep everything — itself, your film, your index — in one folder, so you can
carry it between the office and home with nothing installed and nothing left behind.

Put **PigskinCutter.exe** in a folder on the stick, make an empty file next to it called
**portable.txt**, and run it. It creates a **data** folder right there and uses that as
your library instead of your Documents.

One thing stays on each computer: the hardware-encoding test result. That's deliberate —
the graphics chip is different on every machine, so the app re-tests rather than trusting
the last computer's answer.

---

## Common questions

**The play grid is empty.**
Click **All plays** at the top of Clip Cutter, or pick a different film from the box in
the top-right.

**A clip won't export.**
A play with no start/end time can't be cut yet (it needs trimming or a tag pass).
Those are skipped, and the app tells you how many.

**Everything looks broken, or it says "Failed to fetch".**
The app's engine probably isn't running. Close it and open it again — nothing you did
caused it.

**Windows says the publisher is unknown when I install.**
Expected. The app isn't code-signed. Click **More info → Run anyway**.

**Can I hurt my film?**
No. The app only reads your film and makes new clips. Originals are safe.

---

*Something acting up? Message whoever set this up for you, and mention what you
clicked right before it happened — that's usually enough to fix it fast.*
