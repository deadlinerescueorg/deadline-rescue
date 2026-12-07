# Live demo runbook

Three scenarios, matching [the proposal](proposal.md) section 5, plus an
optional fourth on rest rules. The seed
script writes inputs dated from the day it runs, so the demo never goes stale.
Run it on the day of the demo (deadlines land 3 to 9 days out).

## Core path (about 8 minutes)

Everything marked **Optional** below can be skipped. For a 10 minute slot, do
these seven steps and keep the rest for questions:

1. **Scenario 1, steps 1-3:** drop the calendar and the syllabus, check the
   four assignments.
2. **Scenario 1, steps 4-5:** make the plan, approve it.
3. **Scenario 2, steps 1-5** (`?demo=missed`): mark a session **Missed**, fit
   the rest, read **About this plan**, approve.
4. **Scenario 3, part B, steps 1-4** (`?demo=loaded`): the overload that does
   not fit, the email asking for more time, then **Allow up to 6 h a day**.
5. **Preview before you save** (`?demo=missed`): **Settings → Rest**, **Sunday**,
   **Preview how this changes my week**, **Never mind**. (Settings is long;
   the **Jump to** pills under its title, such as **Rest**, scroll straight to
   a section.)
6. **Relief touches:** the **This week** recap, then **Settings → Appearance**
   (Dark, a palette).
7. **Spanish:** **Settings → Language → Español**, then back.

With time to spare, add steps from
[Explore and adjust the plan](#optional-explore-and-adjust-the-plan).

`ui/e2e/record-demo.spec.js` films exactly this path (see [Video](#video)).

```sh
python -m scripts.demo --serve              # seed and serve on :8000
python -m scripts.demo --rehearse           # headless check of all three, no server
python -m scripts.demo --serve --port 8123  # another port
# Tests only: --now 2026-12-07T10:00:00-05:00 freezes the clock (the live demo uses the real one)
```

`--serve` starts the combined app on fresh throwaway databases
(`DEADLINE_DB`, `DEADLINE_PLAN_DB`, `DEADLINE_AGENT_DB` in a temp folder, or
`--db-dir`). It writes the inputs to `demo-output/` (git-ignored) and prints
one URL per scenario plus the file paths to drag in. Each URL opens its own
pre-seeded workspace (a 4 hour daily limit and 9 AM to 9 PM study hours are
already saved), so the scenarios do not depend on each other:

| Scenario | URL | Starts with |
| --- | --- | --- |
| 1. A successful plan | `http://127.0.0.1:8000/?demo=fresh` | an empty workspace (also the default) |
| 2. Recovery after a missed session | `http://127.0.0.1:8000/?demo=missed` | a plan approved yesterday, 30 minutes logged |
| 3. Clarify or cannot fit | `http://127.0.0.1:8000/?demo=loaded` | the syllabus and calendar saved, no plan |

The workspace is a browser cookie, so open **one scenario URL at a time**:
opening another switches every tab of that browser to it. (Use a separate
browser profile or a private window if you want two side by side.) The demo
cookies are fixed and public, so the server only listens on `127.0.0.1`, and
`--db-dir` files named `intake`, `plans` and `agent` `.sqlite3` are wiped on every run.
Scenario URLs are never cached, so going back to an earlier one works. After
switching, let the page finish loading; if it still shows the wrong workspace,
reload once.

## Pre-demo checklist

1. `git pull` on `main`.
2. `cd ui && npm ci && npm run build` (the server refuses to start without
   `ui/dist`).
3. `python -m scripts.demo --rehearse` prints eleven `PASS` lines. Anything else,
   stop and read the `FAIL` detail.
4. Only if you will show chat: have your own Gemini key (from
   [Google AI Studio](https://aistudio.google.com/apikey)) or OpenRouter key
   ready to paste. The server needs no model key and ignores any in its
   environment; chat runs on the key you enter in the browser.
5. `python -m scripts.demo --serve`, then open each of the three URLs once
   to confirm it loads, then leave the browser on scenario 1. Set the browser to the same time zone as
   the plan (America/New_York); the page adopts it automatically in scenario 2.

### Reset in one minute

Press Ctrl+C, rerun `python -m scripts.demo --serve`, and reopen the scenario
URL. This wipes the databases, rewrites the inputs for today and reseeds all
three workspaces. If the date changed overnight, this also moves every deadline.

## Scenario 1: a successful plan

Open `http://127.0.0.1:8000/?demo=fresh`. Heading: **Let’s get you a plan.**

1. Under **Plan around your calendar**, drop `demo-output/busy-calendar.ics`
   on **Drop an .ics calendar here**, then select **Add calendar** (the hint
   shows the two-week range it covers). Expect "Added busy-calendar.ics: 8 busy
   times." Either order works: once assignments are being checked or saved,
   select **Add a calendar** next to **Add more** to bring this area back.
   Say: "Classes and a job are busy time; study sessions avoid them."
2. Under **Add work**, drop `demo-output/syllabus.pdf` on the **Upload a
   syllabus** area (**Drop a PDF here**), or paste `syllabus.txt` into
   **Paste assignment instructions**. Select **Find assignments**.
   Say: "Intake reads deadlines written in ET and the effort estimates."
3. **Check details** lists four assignments. Each shows **Due** and **Time
   needed (hours)** already filled and a note "Converted from ET to
   America/New_York. Verify the deadline." Open **See where this came from** to
   show the source line. Select **Save 4 assignments**.
4. Hero reads **You have 17 hours of work before Wed, Dec 16.** (the last deadline; Final Presentation is nine days out) Select **Make my plan**.
   Expected: **Here’s your plan: 17 hours over 5 days.** (6 late in the evening) and a week grid.
   Say: "Every session is validated independently; nothing is approved yet."
5. Select **Approve this plan**. Expected: **Plan approved: 17 hours over 5
   days. Every deadline in these two weeks is covered.** and hero **You’re on
   track.**
6. Select **Download calendar (.ics)**; `deadline-rescue.ics` downloads with
   one event per session.
7. Optional, **Break into steps**: under **Final Presentation** in **Your
   assignments**, open **Break into steps**, add "Outline the slides" with 2
   hours and select **Add step**. The assignment now shows **Step 1: Outline
   the slides** (the time is carved out of the same total) and the approved plan
   is set aside with "Replan to update it". Say: "Big work gets ordered steps;
   nothing is lost." Replan to bring a fresh draft.
8. Optional, **Settings → Saved documents**: the syllabus text kept for
   answering questions with quotes (**syllabus.pdf · COMS W4995**), with a
   **Delete document** button; deleting it keeps the assignments. Quoted answers
   need your own model key, so they are not part of the offline demo.
   Optional: **Settings → Calendar → Subscribe in your calendar app** makes a
   private subscription link instead, so later approvals reach the calendar
   without another download. Say: "Anyone with the link can see session titles
   and times; **Get a new link** or **Turn off** ends it."
9. Optional, **Exam or quiz**: in **Your assignments**, tick **Exam or quiz**
   on an assignment. The approved plan is set aside; select **Make a new
   draft** (a replan keeps approved sessions first, which can keep review
   where it was). **About this plan** now says how its review is spread
   ("... review is spread over Mon, Wed, and Thu, a little each day, which
   helps it stick."). Say: "Exams get spaced review instead of one long
   night; deadline work still comes first." Untick it to put the demo back.

## Scenario 2: recovery after a missed work session

Open `http://127.0.0.1:8000/?demo=missed`. The plan was approved yesterday, so
its earlier sessions have passed and nobody has said how they went. Only 30
minutes of **Problem Set 3** are logged. Heading: **Your plan needs a quick
refresh.**

1. In **Your plan**, **How did it go?** lists the finished sessions, and the
   same sessions on the week grid carry a **How did it go?** link. Each row has
   **Done**, **Partly** (15, 30 or 45 minutes, or **Other minutes**) and
   **Missed**.
2. Say: "I missed yesterday's session, so some of this work is not done."
   Select **Missed** on the first row. Expected: "No problem, it happens." with
   one button, **Fit the rest into my week**, and the row disappears. After a
   reload it does not come back. (**Done** would log the session's minutes
   instead.)
3. Select **Fit the rest into my week** right away. The offer is not kept
   across a reload; after one, use **Replan, keeping what I can**, which is
   the same replan and is shown whenever the plan needs a refresh.
4. Expected: status **Draft ready. Look it over, then approve it.** Most
   upcoming sessions are unchanged; open **About this plan**: the lines are
   mostly "added" lines for the missed work ("Problem Set 3: added Mon, Dec 7,
   2:30-3:00 PM."); depending on the hour, one line may instead move a session
   ("... moved from ... because other changes needed that time."). The grid
   marks the new sessions **New**.
5. Select **Approve this plan** to finish.

The rehearsal asserts this: nearly all upcoming sessions kept, missed work moved
or added back, every change explained. Counts vary with the hour (for example
24 kept, 0 moved, 9 added at 10 AM).

### Optional: the focus timer

Before step 2, select **Start session** on the first row of **How did it
go?** (or on a session under **Today**, from 15 minutes before it begins). A calm
full-screen view shows the assignment and a large clock; **Pause** and
**Resume** leave paused time out, and a reload brings the same timer back.
Select **I'm done**: the view says how long you focused and asks "How did it
go?" with the real minutes already filled in. **Done** logs the session as
usual and keeps the real minutes beside it for pace learning ("You focused
for ..."). The real minutes are never logged as progress, so the plan stays
the same. If you do this, Missed in step 2 goes on the next row.

### Optional: the chat path

Needs your own key (see the checklist). Open **Settings → Assistant** (or
select **Add a key** in the assistant column), choose the provider, paste the
key, keep the suggested model and select **Test key**, then **Save**. Leave
**Remember on this device** off so the key is gone when the tab closes. Paste
it off screen, or with the key field hidden, if you are projecting. Then in
the **assistant** column try "I missed yesterday's session on Problem Set 3".
Changes to saved records arrive as proposals you apply; it cannot approve a
plan for you. Without a key the assistant column asks for one and everything
else still works.

## Scenario 3: a case that needs clarification or cannot fit

Open `http://127.0.0.1:8000/?demo=loaded` (syllabus and calendar already
saved; **Your assignments** lists four).

**Part A, the ambiguous deadline.**

1. Select **Add more**, paste `demo-output/ambiguous-deadline.txt` into
   **Paste assignment instructions**, select **Find assignments**.
2. **Check details** shows **Peer Review** with an empty **Due** field
   highlighted, the note **The text didn’t say clearly. When is it due?** and
   the source open under **See where this came from** ("due next Friday").
   Say: "It does not guess a date. It asks."
3. Pick a date and time in **Due** and **Save 1 assignment** (or discard it
   with the Discard button, to keep part B clean).

**Part B, a workload that does not fit.**

1. Select **Add more**, paste `demo-output/overload.txt`, **Find
   assignments**, then **Save 1 assignment**. This adds a 13 hour Take-Home Exam
   due in 4 days.
2. Select **Make my plan** (or **Replan**). Expected: hero **This stretch is
   tight, but there are options.**, the notice **The work doesn’t fit in these
   two weeks as things stand.**, and an explanation such as "Work due by ...
   needs 17 hours, but only 16 hours of study time remain before then."
3. Under **Ways to make it fit**, select **Allow up to 6 h a day** (hint:
   "Your limit is 4 h a day now."). **Study from 7 AM to 11 PM** is also offered.
   The plan is remade automatically: **Here’s your plan**. Say: "One click and
   the limit is saved in Settings under **Study limits**."
4. Instead, before step 3, note that **Which assignment?** already starts on
   **Take-Home Exam**, the one the plan leaves short (when equally important
   work doesn't fit, the later deadline gives way); select **Draft
   an email asking for more time**. A
   dialog opens with an editable **Subject** and **Email** (a short, polite note
   with `[Instructor name]` and `[Your name]` to fill in, the real due date and
   a specific new deadline the solver found), plus **Copy** and **Open in email
   app**. Say: "You review and send it yourself; the app never sends email."
   Without a model key this is a fixed template filled in by the server; with a
   key the assistant phrases it, and any wording that disagrees with the plan is
   replaced by the template. Press Escape to close.

**Part B, alternative: when it cannot all fit.** Repeat steps 1-2, then instead
of step 3:

1. Select **Make the best plan anyway** (hint: "Plan what fits, most important
   first. You’ll see exactly what gets less time."). Expected: hero **Here’s the
   best plan that fits.**, a calm summary of what gets less time, and a mark
   such as **Gets ... of 13 h in this plan** on the assignment under **Your
   assignments**. Say: "It never says everything is covered; it says what was
   cut and why."
2. Change **Priority for ...** on an assignment, then **Make the best plan
   again** to see the trade-off move. The cut-short assignment also offers
   **Draft an email asking for more time**. **Approve this plan** and **Download
   calendar (.ics)** work as usual. No model key needed.

If you did part A's date entry, the extra Peer Review is a small assignment
and the plan still fits at 6 hours.

## Scenario 4: rest the planner protects

Optional, after scenario 2 (same `?demo=missed` workspace with its approved
plan; the end-to-end suite runs it last and clears the rules afterwards).

1. Open **Settings → Rest**. Tick **Sunday** under **Days off**, **Add a meal
   time** (12:00 to 13:00), tick **No study before** and set 14:00, then
   **Save rest**. Expected: "Rest saved. Your next plan keeps this time free."
2. Close Settings and select **Replan, keeping what I can**. Under **About this
   plan**: "Your rest is protected: Sundays off, 12:00-1:00 PM kept free for
   meals, and no study before 2:00 PM.", and moves such as "...: you don't study
   before 2:00 PM, so this moved from ...". Say: "Rest is a hard rule, checked
   twice, and the plan names the rule."
3. Back in **Rest**, also tick Tuesday to Saturday (Monday can't be ticked:
   every week keeps a study day), save, and make the plan again. Expected: "The
   work doesn’t fit ...", with the reason naming your rest, **Use some rest time,
   just this once** first, and **Change my rest rules**, which opens Settings at
   Rest.
4. Select **Use some rest time, just this once**. Expected: a plan with "This
   plan uses some of your rest time, just this once." and, under **About this
   plan**, how much it borrowed and where. The rules stay saved for the next
   plan. Clear them in **Rest** afterwards.

### Preview before you save, "what if" (core step 5)

In the same `?demo=missed` workspace, before the Rest steps above (or after
clearing the rules):

1. Open **Settings → Rest** and tick **Sunday**, but do not save. Select
   **Preview how this changes my week (rest)**. Expected: **What this would do**
   with a sentence such as "This would add 6 sessions on Mon, Thu, and Fri.
   Everything is still on time." (or "This would not change your plan."), and
   "Nothing is saved until you choose." Say: "Nothing has changed yet."
2. Select **Never mind**. The preview closes; Sunday stays ticked in the form,
   but nothing is stored (the approved plan is unchanged until you save).
3. Preview again and select **Save this change**. Expected: "Rest saved.
   Rechecking your plan." and then a new draft to look over. Clear the rule in
   **Rest** afterwards.

### The weekly recap and appearance (core step 6)

In `?demo=missed`, select **This week** (under **Your plan**): one calm
sentence such as "This week you studied 30 minutes across 1 day. That's real
progress.", never a scolding; **Dismiss** closes it. Then **Settings →
Appearance**: pick **Dark** and a colour (**Green**, **Blue**, **Purple**,
**Pink**); it applies at once and is kept on this device. Say: "The page is
meant to feel like relief, so even the colours are yours to choose." Put it back
with **Match system** and **Green**.

### The Spanish interface (core step 7)

In any workspace, open **Settings → Language** and select **Español**. Expected:
the Settings panel, the headline, the weekly schedule and every button switch to
Spanish at once, times move to a 24-hour clock ("16:00" instead of "4:00 PM"),
and the notes the server writes (the "About this plan" explanation, what-if
summaries, the weekly recap) arrive in Spanish after the next refresh. Say: "The
choice is kept on this device and overrides the browser's language." Select
**Usar el de mi navegador** (Match my browser) to return to the default.

The small review notes under each assignment in **Check details** ("Convertida
de ET a America/New_York. Verifica la fecha límite.") and the extension email
("Solicitud de prórroga: ...") are in Spanish too. (The notes are written when
a file is read, so select **Español** first, then add the syllabus; a syllabus
read in English keeps its English notes until it is read again.) The one thing that stays in
English is the assignment titles, which come from the English syllabus.

### Optional: explore and adjust the plan

These need no model key and work in any workspace that has a plan
(`?demo=missed` is the easiest). They are not in the rehearsal, so try each
once before presenting.

1. **Study-week chart:** the chart in the hero (**Explore study days**) shows
   how much study time each day holds; hover or tab through the days.
2. **Deadline map:** above the week grid, each assignment shows its study days,
   its due date and the time left between the last session and the deadline.
   **Find a study slot** lists open start times for an upcoming session;
   **Missed sessions** with **Recover missed session** appear once a past
   session is marked missed.
3. **Move and pin:** drag a study block, or use its ↔ button, to open **Move
   session**. The new time is checked first, then **Confirm move** (or
   **Cancel**). The ◇ button pins a session so later replans keep it there.
   Say: "You can move things by hand, and the planner checks the move first."
4. **Replay moves:** after a replan that moved sessions (for example after
   saving a rest rule), select **Replay moves** above the week grid to step
   through each move, from its previous time to its new one. A replan that only
   adds sessions has no moves, so the button does not appear.
5. **Try a change:** under **Your plan**, select **Try a change**, then drag the
   **Daily study limit** or choose **Block an evening**. **Compare plans** shows
   the **Current plan** and the **Preview plan** side by side, with moved, added
   and removed sessions. **Keep current plan** discards the preview; **Keep
   preview as draft** saves the limits and makes a new draft, which still needs
   approval. (Without a plan to compare, the buttons read **Apply changes** and
   **Reset changes**.) Say: "Explore without committing."

### Optional: offline and install

After one visit the app keeps the plan on the device. With the network off
(browser dev tools, **Offline**), reload: the plan still shows with a calm
offline note and every write disabled. The browser's **Install** option adds it
as an app (`ui/e2e/offline.spec.js` checks the offline part).

## Video

A silent screen recording of the core path (about 3 minutes, 1280x800) is
made by `ui/e2e/record-demo.spec.js`. It is skipped by the normal E2E run and
needs no model key. From `ui/`, with the virtual environment active:

```sh
RECORD_DEMO=1 E2E_PORT=8461 npx playwright test e2e/record-demo.spec.js
ffmpeg -i /tmp/deadline-rescue-demo.webm -c:v libx264 -crf 26 -pix_fmt yuv420p \
  -movflags +faststart /tmp/deadline-rescue-demo.mp4   # optional mp4
```

The `.webm` lands in `/tmp` (set `DEMO_VIDEO` to move it); it is not committed.
The README screenshots come from `e2e/capture-screenshots.spec.js` the same way.

## No network / quota fallback

Everything above runs without the chat model: intake, planning, approval,
download, replan and the one-click fixes are deterministic. For scenario 2
without chat, use **Missed** then **Fit the rest into my week**, as written.
Scenario 3's **Ask the assistant what to change** button needs the model; skip
it and say so.

If scenario 1 goes wrong live, switch to the `?demo=missed` tab: it already
holds an approved plan, so you can still approve, replan and download from it.

## If something looks off

* Page 404 or blank: the UI is not built (step 2).
* Wrong or empty workspace: another tab switched the cookie, or the server was
  reset. Reopen the scenario URL.
* A scenario's numbers differ from this runbook: they depend on the time of
  day; the structure (flagged date, infeasible then feasible or best-effort, moves
  explained) is what the rehearsal guarantees at any hour.
