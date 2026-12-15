# NHL Forecaster — Scope (v1)

_Drafted 13 Dec 2026, about 40% of the way through the 2026‑27 season.
Updated the same day: trust score; player strengths, injuries and power play added as inputs._

## 1. What it is

A personal web app that gives the chance each team wins: before every game, live
during every game, and for the season (playoffs and Stanley Cup).

For every game it gives three things:

- **Pick:** the team more likely to win.
- **Win %:** how likely. "Toronto 41%" should come true about 41% of the time.
- **Trust score:** how solid that % is, and why (see 3f).

NHL games are close to coin flips, so the app's job is to put an honest number on that
uncertainty, not to pretend it can call every game.

### Decisions made

| Question | Decision |
|---|---|
| Who it's for | Just me |
| Platform | Web app, usable in a phone browser |
| Where it runs | Home only: on this Mac. Open it on the Mac, or on a phone on home Wi‑Fi |
| Data budget | Free sources only |
| v1 predictions | Pre-game win odds · Live win probability · Playoff & Cup odds |
| Players in v1 | Yes, as **inputs**: each player's strengths and weaknesses, tonight's lineup and injuries, power play and penalty kill |
| Featured teams | **Seattle Kraken** and **San Jose Sharks** (both Pacific Division) |
| Bookmakers' odds | Side by side with the model on the Tonight screen |
| Alerts | Not in v1, but the live poller is built so they're easy to add later |

### Not in v1

- Player predictions as outputs (goal scorers, points, saves). Players are inputs only.
- Spotting a player hurt *during* a game
- Head-to-head history (a player vs. a specific team or goalie). The samples are tiny
  and mostly noise.
- Push alerts or notifications (planned for later; see the live poller in section 5)
- Accounts, sharing, scaling to many users
- Bet tracking or betting advice
- Paid or licensed data feeds

---

## 2. Data sources (checked 13 Dec 2026)

Every source below was called on 13 Dec 2026 and returned real data.

### NHL feed (`api-web.nhle.com/v1`): free, unofficial, undocumented

| Endpoint | Gives us | How often we read it |
|---|---|---|
| `/standings/now` | Standings, all 32 teams | Nightly |
| `/club-schedule-season/{TEAM}/20262027` | Full schedule and results (**84 games** this season, 29 Sep – 10 Apr) | Nightly |
| `/score/{date}` | Each day's games and their status | Every few minutes on game days |
| `/gamecenter/{id}/play-by-play` | Every event: goals, shots (x/y location, shot type, goalie in net), penalties, faceoffs, hits, strength. Also **who dressed** (all 40 players), once the game starts. | **Every ~20 s during live games** (the feed's cache refreshes every 19 s) |
| `/gamecenter/{id}/landing` | Pre-game goalie comparison and season stats | Morning of game day and before puck drop |
| `/partner-game/US/now` | **Betting odds**, before and during games: moneyline, puck line, total | Every few minutes (it's a snapshot only, with no history) |

The `situationCode` field is four digits: away goalie, away skaters, home skaters,
home goalie. `1551` is 5-on-5. `1531` is a 5-on-3 for the away team. A `0` in a goalie
slot means that net is empty.

The NHL feed has **no lineups before puck drop**. The box score for a future game is
empty. Before the game we rely on Daily Faceoff's projected lineup.

### MoneyPuck (free, credit them)

- `seasonSummary/{year}/regular/teams.csv`: team expected goals (xG), shot share,
  score- and venue-adjusted xG, broken out by strength.
- `seasonSummary/{year}/regular/skaters.csv`: about 150 stats per player, split into
  5-on-5, power play (5-on-4), penalty kill (4-on-5) and other. Includes ice time,
  expected goals for and against while the player is on the ice, the player's own
  expected goals, and **penalties taken and drawn**.
- `seasonSummary/{year}/regular/goalies.csv`: goalie stats with the same splits.
- `shots_{year}.zip` (~20 MB per season, 2007 onward): every shot with an xG value
  (2024 and 2025 checked). Use these to train and check our own xG.

### Daily Faceoff (free web pages, personal use)

- **Starting goalies:** projected and confirmed starters. This is the most valuable
  input for a single game.
- **Line combinations** for each team: forwards, defence pairs, **power-play units**,
  goalies and **injuries**.
- We read them politely, a few times on each game day. If a read fails, use the last
  known lineup and the team's #1 goalie, and mark the game "lineup unconfirmed".

### History we can't get later for free: start logging on day 1

- **Betting odds.** The NHL feed only shows *now*. Every snapshot we don't save is gone
  for good, and these are our benchmark.
- **Starting-goalie reports**, including when each one was confirmed.
- **Projected lineups and injury reports**, including when each changed.
- **Our own predictions.** Every prediction is saved with a timestamp *before* the
  game and never overwritten. Grading has to be honest.

---

## 3. Design: one engine, three predictions

All three predictions run on one engine: **a scoring rate for each team** (expected
goals per minute). The rate depends on:

- **the players in tonight's lineup**: each player's attack and defence ratings,
  weighted by how much ice time they're expected to get
- the goalie in net
- **the power play and penalty kill**: who's on each unit, and how often each team
  takes and draws penalties
- home ice
- the current strength (5-on-5, power play, 5-on-3, empty net)

| Prediction | How it uses the engine |
|---|---|
| **Pre-game** | Play out 60 minutes from 0–0 → P(home wins in regulation), P(away wins in regulation), P(overtime) → P(win) |
| **Live** | Same as pre-game, but starting from the *current* score, time left, strength and the players actually dressed |
| **Season** | Run the pre-game model on every remaining game, simulate 10,000+ seasons and playoff brackets |

This keeps the three predictions consistent with each other, and lets us test them
the same way.

### 3a. Player ratings: strengths and weaknesses

Each player gets a profile. Ratings use the last ~2 seasons, with recent games weighing
more.

| Rating | What it measures | Source |
|---|---|---|
| 5-on-5 attack | Expected goals *for* the team while the player is on the ice vs. off it | MoneyPuck skaters, 5on5 |
| 5-on-5 defence | Expected goals *against* the team while the player is on vs. off | MoneyPuck skaters, 5on5 |
| Finishing | Goals scored vs. expected goals (pulled strongly toward average, since it's mostly luck) | MoneyPuck skaters |
| Power play | The player's impact on expected goals for while on the power play | MoneyPuck skaters, 5on4 |
| Penalty kill | The player's impact on expected goals against while killing penalties | MoneyPuck skaters, 4on5 |
| Discipline | Penalties taken and drawn per 60 minutes | MoneyPuck skaters |
| Goalie | Goals saved above expected per 60 minutes, at 5-on-5 and on the penalty kill | MoneyPuck goalies |

- **Players with little ice time** (rookies, call-ups) are pulled toward a typical
  depth player, so a lucky 10-game stretch can't make them look like a star.
- **Start simple:** compare the team with the player on vs. off the ice. Upgrade to a
  regression that separates a player from their linemates (RAPM) only if it improves
  the backtest.

**Tonight's lineup and injuries**
- **Before the game:** the projected lineup and injuries from Daily Faceoff. Each player
  is weighted by expected ice time, based on recent games and which line they're on.
- **A missing player** is replaced by whoever moves up, and a call-up gets a
  depth-player rating. The win % shows the cost: "Missing: top-line centre, −4 points".
- **"Day-to-day" or game-time decisions:** we work out the win % both ways (plays /
  doesn't play), weight each by how likely it is, and lower the trust score.
- **At puck drop:** switch to the 40 players actually dressed, from the NHL feed.

**Rough sizes to expect** (to be measured in the backtest, not promised):
- starting goalie vs. backup: often 3–8 points of win %
- a superstar out: about 4–6 points
- a typical regular out: about 1 point or less

### 3b. Power play and penalty kill

About a fifth of NHL goals come on the power play, so special teams get their own model.

- **Power-play strength:** built from the players on that night's power-play units.
  The first unit matters most.
- **Penalty-kill strength:** built from the penalty killers and the goalie.
- **How much power-play time each side gets:** from how often one team takes penalties
  and how often the other draws them. This is partly skill and partly luck, so it's
  pulled toward average.
- **Pre-game:** expected power-play minutes × (power play vs. penalty kill) go into
  each team's expected goals.
- **Live:** when a penalty is called, switch to the power-play and penalty-kill rates
  for its length: 2 minutes, 4 for a double minor, 5 for a major, and the stronger
  rates during a 5-on-3.
- **Example:** in Anaheim–Toronto on 13 Dec, Toronto took 5 penalties to Anaheim's 2.
  Two were 4 seconds apart, and Anaheim scored on the 5-on-3 to go up 3–1. At 5-on-5
  the game was dead even: 3–3 in goals, 46–45 in shot attempts.

### 3c. Pre-game win odds

**Inputs**
- Team strength built from tonight's lineup (3a) and special teams (3b).
- Probable starting goalie.
- Home ice, days of rest, back-to-backs, time zones crossed.

**Model**
- Goal-scoring (Poisson) model fitted on past seasons.
- Two baselines it has to beat:
  - **Elo** (team results only)
  - a **team-level model** with the same engine but team ratings instead of players.
    This shows whether the player layer is worth it.

**Output**
- P(win), P(regulation win), P(goes to overtime), plus the trust score (3f).
- Refreshed when a starting goalie or the lineup is confirmed, and again at puck drop.

### 3d. Live win probability

**Inputs, read every ~20 s:**
- Score, period, time left
- Strength, including 5-on-3s and pulled goalies
- Pre-game team strength, using the players actually dressed

**Model**
- Play out the remaining time from the current state using the engine.
- Penalties switch to the power-play and penalty-kill rates (3b).
- Empty-net goals use their own (high) rate.
- In-game shots and xG only nudge the number. Score and time decide most of it.

**Overtime rules**
- Regular season: 5 minutes 3-on-3, then a shootout (close to 50/50).
- Playoffs: 20-minute 5-on-5 periods until someone scores.

**Calibration:** check it against about 10 seasons of game feeds (2015 onward have shot
locations) and adjust where it's systematically off.

**Test case: Anaheim 4 – Toronto 3, 13 Dec 2026 (game 2026020529)**

| Time | Score (ANA–TOR) | What happened |
|---|---|---|
| 1st, 19:11 | 0–1 | Toronto scores first |
| 1st, 19:34 | 1–1 | Anaheim ties 23 seconds later |
| 2nd, 0:35 | 2–1 | Anaheim goes ahead |
| 2nd, 16:36 and 16:40 | 2–1 | Toronto: two puck-over-glass penalties → 5-on-3 |
| 2nd, 18:26 | 3–1 | Anaheim scores on the 5-on-3 |
| 3rd, 7:43 | 3–2 | Toronto scores |
| 3rd, 9:35 | 3–3 | Toronto ties it |
| 3rd, 13:51 | 4–3 | Anaheim scores the winner |

The live curve has to react sensibly to each of these. The 5-on-3 should cause a sharp
jump in Anaheim's chances even before the goal. Toronto's chances should climb back
toward even at 3–3, then drop steeply after the 13:51 goal.

### 3e. Playoff and Cup odds

- Simulate the rest of this season's actual 84-game schedule 10,000+ times.
- Scoring: 2 points for a win, 1 for an overtime or shootout loss.
- Format: top 3 in each division plus 2 wild cards per conference.
- Tiebreakers: check this season's rules before building.
- **Injured players** are left out of future games until their expected return date.
  If none is listed, leave them out for the next ~10 games.
- Then simulate the playoff bracket as best-of-7 series, with playoff overtime rules.
- Team ratings drift a little through each simulated season, since teams don't stay
  the same strength. Without this the odds come out too confident.
- Output: projected points, P(make playoffs), P(win division), P(each round),
  P(win the Cup). Re-run nightly, and save each night's results to show trends.

### 3f. Trust score: how solid is the %?

The win % is the chance of winning. The trust score says how solid that % is: how much
it could move once missing information arrives, or because the model has little to go on.

Example: "Toronto 58%" with both goalies and lineups confirmed is solid. "Toronto 58%"
with Toronto's starter unknown is shaky: if the backup plays, it could drop to about 48%.

**How it's calculated**
- Run the pre-game model a few hundred times. Each time, vary what we're unsure about:
  - who starts in goal, weighted by how likely each goalie is to start
  - whether each game-time decision plays
  - each player's true strength (players with little ice time vary more)
- The spread of the results gives a range, e.g. "Toronto 58%, likely 54–62%".
- Flags lower the trust and say why:
  - starting goalie not confirmed
  - lineup not confirmed, or a key player is a game-time decision
  - a trade, key injury or coaching change in the last ~7 days
  - few games of data (a new goalie, a team just after a trade)
  - the model and the bookmakers disagree by more than ~8 points

**Levels** (starting points, tuned in the backtest)

| Trust | When |
|---|---|
| High | Range within ±3 points, no flags |
| Medium | Range ±3–7 points, or one flag |
| Low | Range wider than ±7 points, or two or more flags |

**Live games:** the range narrows as the clock runs down. Next to it, show the
next-goal swing, e.g. "If Toronto scores next: 64%. If Anaheim scores next: 21%." That
shows how much one goal can change the current number.

**Rule: the trust score never changes the win %.** The win % already accounts for what
we don't know (e.g. it weighs both possible starting goalies). Trust tells you how much
the % might move, and why.

---

## 4. Screens

1. **Tonight**
   - **Kraken and Sharks first:** their next game (even if it's not tonight), their
     current playoff and Cup odds, and how those odds have moved.
   - Every game: pick, win %, trust level (tap for the range and the reasons),
     starting goalies (projected or confirmed), and the bookmakers' odds side by side,
     with big disagreements highlighted.
   - Key absences and what each costs, e.g. "Missing: top-line centre, −4 points".
   - Live chance and score once a game starts.
2. **Game**
   - Live win-probability chart across the game, with markers for goals, penalties
     and pulled goalies.
   - Current state, including power-play time left, pre-game chance vs. now, and a
     "last updated" time.
   - Next-goal swing: the chance if each team scores next.
3. **Team**
   - Tonight's lineup with each player's strengths and weaknesses: 5-on-5 attack and
     defence, finishing, power play, penalty kill, discipline.
   - Power-play and penalty-kill units, injuries, and how much each absence costs.
4. **Standings and odds**
   - Pacific Division shown first.
   - Projected standings, playoff %, Cup %.
   - Each team's odds over time.
5. **Report card**
   - The pick record, split by win % (toss-up 50–55, lean 55–60, favourite 60–67,
     strong favourite 67+) and by trust level.
   - A calibration chart ("when we said 60%, did it happen 60% of the time?").
   - Comparison with the bookmakers.
   - Biggest upsets.

---

## 5. How it's built

```
[Fetchers] ──raw JSON──▶ [SQLite] ◀── [Models] ──▶ [Predictions log]
  nightly · game-day · live (20 s)         │
                                           ▼
                              [Web server] ──▶ browser / phone
```

- **Python, standard library only** (decided during M0: nothing to install or keep
  updated): fetching data, models, simulation, a small web server.
- **SQLite**: games, plays, players, player ratings by date, lineups (projected and
  actual), injuries, team ratings by date, predictions, odds snapshots, goalie reports.
  Raw JSON and HTML are kept so we can re-run anything.
- **Schedules**:
  - nightly: results, player and team ratings, season simulation
  - game days: goalies, lineups and injuries, odds, pre-game odds
  - live: a poller that runs only while games are on, one request per game every
    ~20 s, never faster than the feed refreshes. It records every change (goal,
    penalty, pulled goalie, win % move) as an event, so alerts can later be added on
    top without reworking it.
- **Front end**: light and mobile-friendly; charts are the main thing on screen.
- **Hosting**: runs on this Mac, home only.
  - Open it in a browser on the Mac, or on a phone on home Wi‑Fi using the Mac's local
    network address.
  - Scheduled jobs run through launchd, the Mac's built-in scheduler. After the Mac
    wakes, they catch up on anything missed.
  - Nothing is exposed to the internet.
- Code that reads each outside source (NHL feed, MoneyPuck, Daily Faceoff) sits in its
  own module, so when one changes we fix one place.

---

## 6. How we know it works

**Rule:** a prediction counts only if it was saved before the game.

**Pre-game**
- Walk-forward backtest on 2021‑22 → 2025‑26: train only on games before the one
  being predicted.
- Scores: log loss and Brier, which measure how good the probabilities are.
- Calibration: grouped into 10% buckets, each bucket within ±3 percentage points.
- Must beat "home team always 54%", Elo, and the team-level model.
- From day 1 of logging, compare with the bookmakers' odds; the goal is to get close
  to them.

**Player layer**
- The player-based model must beat the team-level model on the same backtest. So must
  each piece (finishing, discipline, power-play units); any piece that doesn't help is
  dropped.
- Caveat: past seasons give us the *actual* lineups from game feeds. Live, we only have
  *projected* lineups until puck drop, so the backtest will look a little better than
  real use. Compare the two from M2 on.

**Trust score**
- In the backtest, High-trust predictions must be better calibrated than Low-trust ones.
- Low-trust predictions should move more between the morning and puck drop.
- If neither holds, redesign the trust score or drop it.

**Live**
- Calibration across past game states (e.g. "tied, 10 minutes left", "5-on-3, down
  one").
- Compare with the live odds we log.
- Replay the Anaheim–Toronto test case.

**Season**
- Replay past seasons from the same calendar date.
- Brier score on whether each team made the playoffs.
- Projected points vs. actual points.

**Done when**
- Each piece passes its checks.
- A goal shows in the app within ~30 s of appearing in the NHL feed.
- Nightly odds are ready by morning.

Accuracy will be about 58–62% on picking winners. That ceiling comes from how random
hockey is, not from a bug. The report card shows it honestly.

---

## 7. Milestones (target dates)

| # | Milestone | Target |
|---|---|---|
| M0 | Start logging odds, goalie reports, lineups and injuries, standings; download historical data | **Done 13 Dec** |
| M1 | Team-level pre-game model + backtest + basic **Tonight** screen | **Done 14 Dec** (see BACKTEST.md) |
| M2 | Player ratings, lineups and injuries, power play and penalty kill, trust score + **Team** screen; must beat M1 | **Done 14 Dec** (beats M1 by 0.0025 log loss per game ± 0.0008 after the 14 Dec overtime fix and the 15 Dec lineup-memory change; power play / penalty kill tested and left out of the win %, shown on the Team screen) |
| M3 | Live model + **Game** screen (Anaheim–Toronto replay passes) | **Done 14 Dec** (see LIVE_BACKTEST.md: log loss 0.4921 on 2021‑22 → 2025‑26 vs. 0.5079 for score and time alone; calibrated within 1.7 points; Anaheim–Toronto replay passes; live games read every 20 s) |
| M4 | Season and playoff simulation + **Standings and odds** screen | **Done 15 Dec** (see SEASON_BACKTEST.md: "makes the playoffs" log loss 0.3313 on 2021‑22 → 2025‑26 vs. 0.3680 for standings and luck; points inside the 10–90% range 81%) |
| M5 | **Report card**, polish | **Built 15 Dec**; its verdicts wait for saved games. Trust check on past seasons in TRUST_BACKTEST.md (goalie part passes; "few games" changed from a flag to a note) |
| M6 | Playoff mode: series odds, bracket, playoff overtime | **Built 15 Dec**; checked by replaying the 2025‑26 playoffs. Goes live when this season's playoffs start |

---

## 8. Risks

| Risk | What we do about it |
|---|---|
| The Mac is asleep or off during games: missed live updates and odds snapshots | Keep the Mac awake during game windows (macOS `caffeinate`); jobs catch up on wake; missed snapshots are recorded as gaps, never filled in with made-up values |
| The unofficial NHL feed changes or blocks us | Feed code in one module; keep raw JSON; poll no faster than its 19 s cache |
| Starting goalie unknown until late | Show "projected" vs. "confirmed"; recompute on confirmation |
| Projected lineup wrong, or game-time decisions | Work out both cases; lower trust; switch to the real lineup at puck drop |
| Injury reports are vague ("day-to-day", "upper body") | Treat as a chance of playing, not yes/no; lower trust |
| Player ratings are noisy for players with little ice time | Pull toward a typical depth player; recent seasons only |
| Too many player inputs → overfitting | Every input must beat the team-level model in the backtest, or it's dropped |
| Hockey randomness looks like the model failing | Judge by calibration, not single games; show upsets honestly |
| Feed runs ahead of or behind your TV stream | Show "last updated"; never claim real-time |
| Trades, injuries, coaching changes mid-season | Player-based ratings follow the player to the new team; flag recent changes in trust |
| 84-game season and possible rule changes | Simulator uses the actual schedule; check this season's tiebreakers |
| Daily Faceoff blocks reading the page | Fall back to the last known lineup and the team's #1 goalie; mark the game "lineup unconfirmed" |

---

## 9. Open questions

None. Every decision so far is in the table in section 1.

Still to check during the build (facts, not decisions):
- This season's playoff tiebreaker rules (before M4).
- What exactly Daily Faceoff's pages contain for lines, power-play units and injuries
  (before M2).
