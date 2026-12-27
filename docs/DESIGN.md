# Design guide

How every screen in CC Dispatch should look and behave. It should feel like a
consumer AI app: warm, soft and calm, not a terminal dashboard. Settings and Usage
are the reference: open them first. New features and reworked screens follow this guide;
older screens move to it when they are next changed.

## The idea

**Show the answer, put the detail one tap away.** A front page fits on one phone
screen and says only what you came to check. Each block or row opens a page with
everything behind it.

1. **One screen.** At 390 × 844 a front page doesn't scroll. If it does, move
   something to its own page.
2. **One value per row.** A name and the one number or word that matters. The rest
   goes on the next page.
3. **Say it once.** Not a countdown and a date, or a bar and a sentence that
   repeats it.
4. **Quiet when fine.** Colour and extra text appear only when something needs
   attention. Don't write "all good".
5. **Remove before you add.** Cut a footnote, label or row if nobody would miss it.

## Page anatomy

    ‹  Title                    front page: robot logo; inner page: back arrow
    ┌───────────────────────┐
    │ 48%   30%   67%  31°C │   strip: up to 4 readings, each with a thin bar
    └───────────────────────┘
    ┌───────────────────────┐
    │ ▣  Storage  21 GB  ›  │   menu block: 2 or 3 related rows
    │ ▣  Devices  2 on   ›  │
    └───────────────────────┘
    Section title      context   small title above a block, optional note at right
    ┌───────────────────────┐
    │ …                     │
    └───────────────────────┘

- Content sits in rounded blocks on the page background, 18px apart, with 16px page
  margins. No outlined cards and no boxes inside boxes.
- Group rows by what they are for. Destructive rows go last, in their own block.
- Thin lines separate rows inside a block, never blocks from each other.

## Building blocks

All of these live in `static/index.html`. Use them before writing new CSS.

| Need | Use |
|---|---|
| Block, with optional title | `sBlock(html, title)` |
| Title with a note at the right | `uTitle(title, note)` |
| Menu row that opens a page | `mRow(icon, hue, name, onclick, {val, bad, danger})`, inside `.s-block.menu` |
| Row that expands in place | `sItem({key, color, name, cap, val, pct, body})` |
| Row that does something | `sAction(name, cap, onclick, {danger, go})` |
| On/off | `sSwitch(name, cap, id, onclick)` |
| Choose one of a few | `sChoice(name, id, buttons)`, or `.sys-seg` |
| Label and value | `sysRow(label, value)` inside `.s-facts` |
| Strip of readings | `.m-strip` |
| Reading over time | `trendChart(span, key, color, {lo, hi, cls})`: fixed scale, gaps left open |
| What fills a total | `.st-bar` with a `.t-legend`; the parts must add up |
| Block that is one big button | `.s-block.u-tap` |
| Thin bar | `.s-meter`, coloured with `loadColor(pct)` |
| Day bars | `usageBars(daily, metric, selected, big)` |
| Main action on a page | `.sys-btn`, plus `.danger` if it destroys something |
| Header action | one ⋯ `.hmore` opening `.hpop` rows; reuse the old button as the row |
| Primary filled button | `var(--accent)` background, `#fff` ink, pill or `--r2` |
| Small note, error, success | `.st-note`, plus `.bad` or `.good` |

`sItem` keys share one open/closed set: prefix yours and route the prefix to your
own repaint in `toggleSysItem`. `sysRow` and `sBlock` take HTML, so pass any text
that isn't yours through `esc()`.

## Type, colour, icons

- **Type:** `--ui` everywhere; `--mono` only for code, paths and values in detail
  rows. Page titles 21px/700, sentence case ("Settings", not "SETTINGS"). Menu names
  16px/500, list row names 15px/600, key numbers 17–20px/600, captions and notes
  12–13px, section titles 13px/600 in `--dim`. No all-caps labels or letter-spacing
  anywhere.
- **Surfaces:** warm neutral dark. Page `--bg`, block `--panel`, pressed `--panel2`,
  control `--panel3`, lines `--line`. Floating things (composer, toast, answer
  cards, brief) share `--shadow`. Use the variables, never a new hex value.
- **Accent:** one, clay, the logo's colour. `--accent` fills a primary button with
  white ink (send, New chat, Start, switches that are on); `--accent-hi` is for text,
  icons and outlines on the page (current tab, chosen option, focus); `--accent-soft`
  tints a selection. Blue is no longer "selected": it stays for links, code and data.
- **Meaning:** green fine, amber look soon, red act now or destructive, clay
  selected or primary. Never colour alone: a number or word says it too.
- **Icon tiles:** 30px, radius 8px, bright fill with a dark line icon (24px viewBox,
  2.2 stroke, added to `M_ICONS`). Menu rows only, one hue per row.
- **Radius:** soft. Blocks `--r3` (20px), inner cards and options `--r2` (14px),
  controls `--r` (10px). Segments, chips, search, toast and the FAB are pills
  (999px); the composer is 24px; sheets open with 28px top corners.
- **Tab bar:** a floating pill of icons, as in Instagram: no labels, the current
  tab on a lighter capsule, the page fading out above it.
- **Chat:** in the default view (sans + wrap) the prompt you sent is a chat bubble:
  right-aligned, hugging its text, `--panel3`, no ❯. The send echo has the same
  shape, faded until the real row lands; a prompt Claude has queued is an outline.
  Other views keep a full-width band. Main action on the yard is the "New chat" pill.
- **Header menu:** a header carries the title and one ⋯ button. Secondary actions
  and toggles (ideas, view, notifications, timeline, summary, controls) are rows
  in its drop-down (`.hmenu`/`.hpop`, `toggleHMenu`); a dot on ⋯ says something
  inside wants a look. Destructive rows go last.
- **Strips under a header** (the task checklist) keep the header's 16px margins.
- **Project logos** (History): every Recent row and every folder row leads with
  the project's own 36px logo; chats inside an open folder stay bare. They come from
  `~/.claude/project-logos/<folder>.svg|png`, served by `/api/project_logo/<name>`
  and always shown as an `<img>` (`projLogo`); the folder's initial shows until
  the image loads, and stays if there's none. Agents draw one when they create a
  project (global CLAUDE.md).
- **Chat rows** (yard list, History, a repo's sheet): no avatar or icon. Name and
  time on line one, a status dot before the name only while it works (green) or
  needs you (red); ONE line under it, most urgent first: the question, the live
  step, what it needs, else the gist. No small controls in a row: pin and end live
  in the long-press menu (`openRowMenu`); a pinned chat shows a small pin after its
  name. Only the orchestrator's row wears an icon: its own hub mark (not the app robot, which already heads the page).

## Yard characters

- One flat body in front of darker limbs, with the logo's head and eyes. No
  gradients, glows or drop shadows.
- The headband and helpers carry the project colour. Red and orange are never
  project colours: red means "needs you", and orange vanishes on the body.
- One character per repo. Several chats in it stand as a stack: the lead in front,
  up to two dimmed behind, one repo name, and "21 chats · 3 working". A tap opens
  the list of its chats; a repo with one chat opens straight away.
- State is the dot beside the name, as in the list: green working, red needs you,
  none when idle. Time and background work are quiet text, not chips.
- The platform he stands on is his context bar: grey until 75%, then amber, then red
  from 90%. It stays put while he moves.

## Behaviour

- **Navigation:** each inner page pushes a history entry, so the back arrow and the
  phone's back gesture both work. Copy `SYS_PAGES` / `SYS_VIEWS` / `setSysPage` /
  `openSys`. Tapping a tab always lands on its front page.
- **Touch:** rows at least 44px tall, menu rows 52px. The whole row is the target.
- **Destructive actions:** the first tap arms the button and says what will happen
  ("Tap again to delete 27 GB for good"); the second does it. Changing the
  selection disarms it.
- **Loading:** keep the final layout and shimmer only where the numbers go
  (`.sk-line`). Nothing jumps when data lands, and old numbers stay up during a
  refresh. No bouncing dots.
- **Repaints:** don't rebuild the page when nothing changed, and keep scroll
  position and open rows when it does.
- **Slow work** starts when its page opens, not on the front page.

## Honest numbers

- No reading is "—" or "No reading yet", never 0.
- Say when a number is an estimate, is out of date, or comes from a failed refresh.
- Mark a projection with "~", and don't show one before there is enough data.
- Round on the front page (`$598`, `31°C`) and give the exact figure inside
  (`$597.95`). The two must agree.

## Words

Short and plain: "Resume chats", "21 GB free", "Resets Sat 1:40 AM". Sentence case.
Name things the way the user would, not the way the code does. A caption has to add
something the name doesn't say.

## Before you ship

- [ ] Front page fits 390 × 844 without scrolling; nothing overflows at 340px wide
- [ ] Every row does what its arrow or chevron promises; back works from each page
- [ ] Checked with loading, empty, error and very long values
- [ ] Numbers compared with the API response
- [ ] Looked at screenshots next to Settings and Usage
- [ ] Browser tests against a live server block every request that isn't a GET
