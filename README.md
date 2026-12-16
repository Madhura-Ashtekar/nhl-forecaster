# NHL Forecaster

A personal app that forecasts NHL games: pre-game win odds, live win probability, and
playoff and Cup odds. The full plan is in [SCOPE.md](SCOPE.md).

**Status: every milestone in the scope (M0–M6) is built, as of 15 Dec 2026.** Each morning
the app simulates the rest of the season 10,000 times for playoff and Cup odds (**Standings
and odds** screen, with the real bracket once the playoffs start), and the **Report card**
checks the saved predictions as games finish. Before that came the live win chance
(**Game** screen), starting goalies, lineups and the trust score (**Team** screen), the team
model and backtest (**Tonight** screen), and data logging. What's left is time: the
Report card's verdicts need a few months of saved predictions.

- Open the app: http://localhost:8765 on this Mac, or `http://<this Mac's name>.local:8765`
  on a phone on the home Wi‑Fi (`install-web` prints the exact addresses). It runs in the
  background; `serve` runs it by hand instead.
- How good is it? [BACKTEST.md](BACKTEST.md): on 2021‑22 → 2025‑26, M2's log loss beats
  M1's by 0.0025 per game (± 0.0008); both picked 59.6% of winners (Elo 58.8%, "home team
  always" 53.7%). Its percentages are calibrated within a few points. That backtest knows
  who actually dressed and started; known only the morning before, with each team's last
  lineup, the lead over M1 is about 0.0016, and with no lineup at all it's gone.
- Re-tuning every season: [ROLLING.md](ROLLING.md). Hockey drifts (since 2021‑22 the model
  does better taking back part of recent luck, since 2022‑23 trusting expected goals more),
  so each season the app
  keeps the variant of its settings that did best on all earlier seasons. Scored only on
  seasons after each pick, that beats fixed settings by 0.0006 log loss per game (± 0.0002)
  over 2021‑22 → 2026‑27. From 2026‑27 the pick is taught by the market instead: the
  variant whose chances came closest to Kalshi's prices on the seasons before (a far less
  noisy target than wins and losses). This season's pick is the **luck fade, a smaller
  home edge** (0.07 instead of 0.09) **and opening ratings from the market** (below);
  checked on 2026‑27's results so far it's 0.0029 per game better (± 0.0024) than the
  results rule's pick, and taught the other way round (on 2026‑27's prices, checked on
  2025‑26's results) 0.0019 better (± 0.0008). The market opening by itself: 0.0012 better
  on 2025‑26 (± 0.0005), 0.0019 so far this season (± 0.0022, still noise). Its fair rival,
  pulling every team toward average over the summer with no market, did 0.0016 better on
  2025‑26 but 0.0010 worse this season.
- How does it compare with the market? [MARKET.md](MARKET.md): on 1,847 games since
  2025‑26, Kalshi's price an hour before puck drop beats the model by 0.0029 log loss per
  game (± 0.0019), and blending the two adds nothing to the market. On 2026‑27 so far, with
  this season's settings (market opening included), the gap is 0.0008 (0.6489 vs 0.6481).
- Predictions are saved before every game, so they can be checked honestly later.
- The live chance: [LIVE_BACKTEST.md](LIVE_BACKTEST.md). On every minute of 6,560 test
  games its log loss is 0.4921 (score and time alone: 0.5079), it's calibrated within 1.7
  points, and the Anaheim–Toronto replay moves the way the scope asks.
- Season and playoff odds: [SEASON_BACKTEST.md](SEASON_BACKTEST.md). Replayed from ten
  dates in each of 2021‑22 → 2025‑26, "makes the playoffs" scores 0.3313 log loss (0.3399
  without strength uncertainty, 0.3680 from the standings and luck alone), and the actual
  points land inside the 10–90% range 81% of the time.
- The trust score: [TRUST_BACKTEST.md](TRUST_BACKTEST.md) checks its goalie part on past
  seasons; the Report card checks the rest as saved games pile up.
- Blind test: [BLIND_TEST.md](BLIND_TEST.md) predicts the last few days' games with their
  results hidden, locks the predictions in a file, proves nothing leaked (made-up results
  leave every prediction identical), then scores them. It's a leak check first: a couple
  of weeks of games is too few to measure skill. 30 Nov–14 Dec 2026: 72 of 106 right with
  63.7 expected, log loss 0.6183 (Elo 0.6460, home team always 0.6975).

**Not in this repository:** the database and downloaded data (`data/`), logs, and the
saved pages the parser tests use. `python3 -I run.py init` and `backfill` rebuild the data;
the parser tests skip without the saved pages. Standard library only; built and tested on Python 3.15.

## What it saves

| What | From | How often |
|---|---|---|
| Betting odds (moneyline, puck line, total), with the game state at the time | NHL feed | every minute during games, 5 min before them, hourly otherwise |
| Kalshi prediction-market price of each game in the next 3 days (`market_quotes`), and each finished game's price the hour before and 6 h before (`market_prices`) | Kalshi public market data | every 15 min on game days, every 3 h otherwise |
| Kalshi's "makes the playoffs" prices at noon UTC on opening day, and the team strengths they imply (`data/models/opening.json`) | Kalshi public market data + the season simulator | once a season, on opening day |
| Starting goalies, projected and confirmed, for today and tomorrow | Daily Faceoff | every 15 min on game days, every 3 h otherwise |
| Lineups, power-play and penalty-kill units, injuries | Daily Faceoff | hourly for teams still to play today; all 32 teams daily |
| Standings | NHL feed | every 3 h |
| NHL EDGE tracking totals of every team: skating speed and distance, shot speed and location, zone time (`edge_daily`). EDGE keeps no dated history, so this is the only record of what they were on a day; see [EDGE.md](EDGE.md) | NHL EDGE feed, 2 pages a team | each morning from 10:00 ET after a night of games |
| Schedule and results | NHL feed | hourly on game days, every 6 h otherwise |
| Full play-by-play of each finished game | NHL feed | every 30 min |
| Expected goals for each finished game (the model's main input) | MoneyPuck shot file, only when it changes (about nightly) | checked every 2 h |
| Pre-game predictions for the next 3 days | the model | every 15 min on game days, hourly otherwise |
| Live games: the play-by-play, the live win chance (`live_states`), goals, penalties and pulled goalies (`live_events`) | NHL feed + the live model | every ~20 s while a game is on |

Odds, goalie reports and lineups store a new row only when something changes, with
`first_seen` / `last_seen` times. Every odds poll is logged in `odds_polls`, so gaps
(e.g. the Mac was asleep) are visible and never filled in with made-up values.

## Commands

Always run with `python3 -I` (it stops Python from importing stray files from the folder).
No packages to install: everything uses only Python's standard library.

```bash
python3 -I run.py status                # what's been saved, what's failing, Kraken & Sharks
python3 -I run.py tick                  # run whatever is due right now
python3 -I run.py loop                  # tick every minute in the foreground
python3 -I run.py run odds              # run one job now: teams, schedule, odds, goalies,
                                        #   lineups [--teams SEA SJS | --all], standings, archive,
                                        #   stats, predict, edge
python3 -I run.py serve                 # the web app at http://localhost:8765
python3 -I run.py serve --lan           # ...and on phones on your home Wi-Fi
python3 -I run.py backtest              # re-tune the model and rewrite BACKTEST.md
python3 -I run.py backtest --no-tune    # rewrite BACKTEST.md with the saved settings
python3 -I run.py backtest-live         # test the live win chance, rewrite LIVE_BACKTEST.md,
                                        #   and re-learn the live model's in-game factors
python3 -I run.py backtest-season       # re-tune the season odds, rewrite SEASON_BACKTEST.md
python3 -I run.py backtest-trust        # check the trust score on past seasons (TRUST_BACKTEST.md)
python3 -I run.py blind-test --days 5   # predict recent games blind, check for leaks, score (BLIND_TEST.md)
python3 -I run.py backtest-rolling      # re-tune each season on the ones before, pick this season's (ROLLING.md)
python3 -I run.py kalshi                # download Kalshi's past prices, compare the model with the market (MARKET.md)
python3 -I run.py kalshi --preseason    # ...and work out every season's opening ratings from the market again
python3 -I run.py run season            # simulate the season now (normally each morning)
python3 -I run.py run season-schedule   # fetch the whole season's schedule (normally daily)
python3 -I run.py season-history        # replay this season's odds for past dates (for the charts)
python3 -I run.py backfill all          # download past seasons (safe to stop and re-run)
python3 -I run.py install-schedule      # run `tick` every minute in the background (launchd)
python3 -I run.py uninstall-schedule
python3 -I run.py install-web           # keep the web app running on the home network (launchd)
python3 -I run.py uninstall-web
python3 -I run.py selftest              # run the tests
```

The two background jobs (`~/Library/LaunchAgents/local.nhl-forecaster.tick.plist` and
`local.nhl-forecaster.web.plist`) point at this folder. Before deleting or moving the folder,
run `uninstall-schedule` and `uninstall-web`. After a move, install them again from the new
place. Their own errors go to `logs/launchd.err.log` and `logs/launchd.web.err.log`.

While a game is on, the background `tick` doesn't finish after one pass: it stays, running
the due jobs each minute and reading every live game every ~20 seconds, and hands back to
launchd when no game is on (launchd starts the next tick a minute after the last one ends,
so finishing each minute would leave gaps of over a minute between live reads). It also
hands back when the code changes, so edits take effect within about two minutes.

## The pre-game model (M2)

- **Team ratings** (from M1): each team has an attack and a defence rating that move a
  little after every game, toward what happened: mostly actual goals, partly expected
  goals (xG). Empty-net and overtime goals are left out. Plus home ice and back-to-backs.
- **Starting goalies**: each goalie is rated on goals saved above expected (shrunk toward
  average when there's little to go on). Tonight's starter is compared with the team's
  usual mix. If the starter isn't confirmed, the win % averages over who might start, and
  the trust score shows "if X starts" alternatives.
- **Lineups and injuries**: Daily Faceoff's projected lineup vs. the team's usual 18
  skaters. Each skater has a value from the two seasons before this one (5‑on‑5 ice time
  and on‑ice vs. off‑ice expected goals). Missing a top player costs a few points. Since
  15 Dec the model's "usual" has a long memory, so a regular out for weeks (MacKinnon
  since 12 Nov) still counts as missing; the app's "vs. usual" lines, the Missing list and
  the trust flags still mean the last 20 games or so.
- **Opening ratings from the market** (preseason.py; part of this season's pick): over the
  summer the ratings carry last season, but the market knows the trades, signings and
  injuries, and October was the model's worst month against it. So on opening day the
  app reads Kalshi's "makes the playoffs" price for every team (at noon UTC, before any
  game) and turns it into a team strength: it simulates the season with the model (each
  team at its usual lineup) and moves each team's own rating by the gap between the
  market's chance and the simulated one, at the rate strength buys playoff chances across
  the league. A team the market agrees with stays put, whatever its division or schedule.
  Each team then starts half way between its own rating and the market's, and results
  take over from there. For 2026‑27 the market saw San Jose at 57% to make the playoffs
  where the model had 25%, and Pittsburgh at 27% where it had 67%. A new season needs
  only `config.CURRENT_SEASON` moved on and `backtest-rolling` run again; the opening
  strengths are worked out on their own on opening day (the `kalshi` job).
- **Home edge** 0.09 in scoring rate (tuned on 2016–21); this season 0.07, the market's
  pick (ROLLING.md): home teams have won less often lately, and the market saw it first.
- **Luck fade** (part of this season's pick, ROLLING.md): the ratings learn mostly from goals,
  which carry finishing talent but also bounces. When predicting, the model takes back a
  tenth of each team's goals above (or below) expected over its last 20 games. The card
  says so when it moves a team by a point or more ("Recent luck").
- No projected lineup yet: the team's next game assumes it dresses as in its last game.
- Ratings → expected goals for each side → chances of a regulation win, overtime, and
  the final win % (overtime and shootouts included). Who wins a game that reaches
  overtime is fitted on past overtimes only: close to a coin flip, leaning a little to the
  stronger team (since 14 Dec; the same split the live model uses).
- **Trust score** next to every win %: High, Medium or Low, with how far goalie news could
  still move it (the range covers goalies only) and the reasons (unconfirmed goalie, game-time decision, a key player just out,
  a big gap to the bookmakers, a new goalie). It never changes the win %. A team with
  few games so far is shown as a note but doesn't lower the trust: on past seasons those
  games moved no more by puck drop and were no worse calibrated (TRUST_BACKTEST.md).
- **Playoff games**: no shootout, so a tie after regulation is won by whoever scores
  first (each side's share of the scoring). Home ice stays as in the regular season: on
  905 past playoff games a separate, smaller playoff home edge did worse on the test
  seasons. The model says home teams win 54.6% of playoff games; they won 51.4%, within
  about two standard errors.
- Every part must earn its place on the backtest: tuned on 2016‑17 → 2020‑21, judged on
  2021‑22 → 2025‑26 without re-tuning. Those test seasons have since been looked at for
  several decisions, so they flatter the model a little; the clean check from here on is
  the saved predictions, each stamped with the settings version that made it. Power play / penalty kill didn't help the win %, so
  it is shown on the Team screen but left out of the model (see BACKTEST.md). Nor did team
  special teams, discipline, style (rush, rebounds, forecheck, point shots), style-vs-style
  matchups or finishing talent: [STYLE.md](STYLE.md). Nor did last season's NHL EDGE
  tracking stats (speed, distance, zone time): [EDGE.md](EDGE.md).
- A prediction counts only if it was saved before puck drop (`predictions` table). The
  page shows the latest one saved before the game. Games before 14 Dec show M1's pick.

## Season and playoff odds (M4, M6)

- **Each morning** after 4 am Eastern (never during a game), every game left on this
  season's real 84-game schedule is played out 10,000 times with M2's chances (home ice,
  back-to-backs, each team's usual goalies, and its latest lineup for its next 10 games,
  so injured players are missing). Two points for a win, one for an overtime or shootout
  loss; ties in the table go by regulation wins, then regulation + overtime wins, then
  wins (this season's rules).
- **Teams don't stay the same strength**: each simulated season draws how far each team
  really is from its rating today (±0.04 on the log scale of scoring rates) and lets it
  drift (±0.2 over a whole season, less as the season runs out). Without this the odds
  come out too sure of themselves: the actual points fell inside the 10–90% range 72% of
  the time instead of 81%.
- **Playoffs**: top 3 in each division plus 2 wild cards per conference, best of 7
  (2‑2‑1‑1‑1), overtime to a goal. Over 120 past series the model's series chances scored
  0.6376 log loss ("the team with home ice wins 60%": 0.6730).
- **Once the playoffs start** the real bracket and each series' score come from the
  schedule, finished games teach the model, and nothing drifts any more. Replaying last
  season's playoffs this way, Carolina (the champion) went from 14% before the playoffs
  to 38% during the Final; teams already out never won a simulated Cup.
- Saved each day in `season_odds`, so the screens can show how the odds moved. Dates
  before 15 Dec 2026 were replayed afterwards (`season-history`) from what was known on
  each date.

## Report card and trust checks (M5)

- **Report card** (`/report`): only predictions saved before puck drop count (logging
  started 14 Dec 2026). Until a few hundred pile up, this season's earlier games are
  shown separately, predicted walk-forward by today's model, for context: 319 of 534
  picks won (59.7%), log loss 0.6567. Pick record by confidence (toss-up, lean,
  favourite, strong favourite), a calibration chart, the record by trust level, model vs.
  bookmakers, and the biggest upsets.
- **Trust checks** (scope section 6): the Report card gives a verdict once each trust
  level has 100 saved games. Until then, TRUST_BACKTEST.md checks the goalie part on
  6,560 past games, predicted in the morning with the starters unknown and again at puck
  drop: Medium-trust games moved 1.7 points on average, High-trust 1.0; the puck-drop
  chance landed inside the morning's likely range 92% of the time; both levels are
  calibrated within luck.

## The live model (M3)

- **Start**: each team's pre-game scoring rate from M2, with the skaters who actually
  dressed and the goalies actually in net.
- **Play it out**: from the current score, time and strength to the end of regulation, in
  5-second steps, using how goals have come in ~15,000 past games: trailing teams score
  more late, power plays score 2.6× as often, a 5‑on‑3 6.4×, an empty net 8.6×, and so on.
  Penalties are tracked as the referee would (a power-play goal ends a minor, a double
  minor loses half, coincidental minors cancel or play 4‑on‑4, a third penalty waits).
  A trailing team's goalie pulled in the last six minutes counts as an extra attacker;
  earlier it's a delayed penalty and changes nothing.
- **Overtime**: a tie goes to 3‑on‑3 and a shootout (regular season), refit on past
  overtimes; in the playoffs, 20-minute 5‑on‑5 periods until a goal.
- **Tested and left out**: shots during the game (they point the wrong way: trailing teams
  shoot more), and uncertainty in team strength. Details in LIVE_BACKTEST.md.
- `backtest-live` re-learns the in-game factors from every completed season.

## Screens

- **Tonight** (`/`): every game with model vs. bookmakers and Kalshi, starting goalies, who's out
  and what it costs, and the trust score (tap it for the reasons).
- **Team** (`/team?t=SEA`; tap a team name): next game, who's out and what each absence
  costs, the projected lineup with each player's strengths (attack, defence, power play,
  penalty kill, finishing, discipline), power-play and penalty-kill units, and goalies.
- **Game** (`/game?id=2026020529`; "Game page" on a card): the win chance through the game
  as a chart, with goals, power plays (taller for a 5‑on‑3) and pulled goalies marked;
  the score, period and clock, power-play time left, the chance if each team scores
  next, the bookmakers' live price, and the pre-game chance. While a game is on it checks
  for news every 10 seconds (the NHL feed is read every ~20), so a goal shows within ~30 s.
  Finished games are replayed from the saved play-by-play.
- **Standings and odds** (`/standings`): the Kraken's and Sharks' playoff chances through
  the season (point at the chart, or use the arrow keys; a table view below it), then
  each division (Pacific first) with points, projected points and range, playoff %, the
  week's move, division %, Cup % and a small trend line. Every round's odds below. In the
  playoffs: the bracket, with each series' score and each team's chance to win it.
- **Report card** (`/report`): see above.
- The Kraken and Sharks cards on **Tonight** show their playoff and Cup odds and the
  week's move (in the playoffs: the series score and the chance to win the series).

On a phone: open the `.local` address that `install-web` prints (it keeps working if the
Mac's Wi‑Fi address changes). The page only reads data and answers only devices on a
local network, never the internet. On someone else's network (a café, a hotel), the
people on that network could open it too; run `uninstall-web` before travelling if that
matters. If the macOS firewall is turned on, macOS asks once whether Python may accept
incoming connections.

## Where things are

| Path | What |
|---|---|
| `data/nhl.sqlite` | The database (tables listed in `src/nhlf/db.py`) |
| `data/raw/` | Compressed copy of each fetched response, kept only when it changed |
| `data/history/nhl/pbp/<season>/<game>.json.gz` | Full play-by-play of every finished game since 2015-16 |
| `data/history/moneypuck/` | MoneyPuck season summaries, shot-level files, game-by-game team file |
| `data/models/pregame_params.json` | The model settings the backtest tuned, its headline results, and this season's pick |
| `BACKTEST.md` | The pre-game backtest report |
| `ROLLING.md` | Re-tuning every season, and this season's pick |
| `MARKET.md` | The model vs. Kalshi's prices on every game since 2025‑26 |
| `STYLE.md` | Special teams, style, matchups and finishing: tested blind, not added |
| `EDGE.md` | NHL EDGE tracking stats (speed, distance, zone time): tested blind, not added |
| `data/models/opening.json` | Each season's opening strengths from Kalshi's preseason playoff prices, with the prices and the model's own view |
| `data/history/kalshi/candles/` | Kalshi's hourly prices before each past game (settled, so never fetched twice) |
| `LIVE_BACKTEST.md` | The live win chance's backtest report |
| `SEASON_BACKTEST.md` | The season and playoff odds' backtest report |
| `TRUST_BACKTEST.md` | The trust score's check on past seasons |
| `BLIND_TEST.md` | Recent games predicted with their results hidden, with the leak checks |
| `data/blind/` | The locked blind-test predictions (no results in them) |
| `data/models/season_params.json` | The season simulation's tuned settings and test results |
| `data/models/season_replay.json` | This season's walk-forward predictions, for the Report card |
| `data/raw/live/<game>.json.gz` | The latest play-by-play of each game read live |
| `data/models/live_factors.json` | What the live model learned about in-game scoring |
| `data/models/ingame.json.gz` | Every past game's timeline (score, strength, penalties), cached for the live backtest |
| `logs/nhlf.log` | Log of every job run |
| `src/nhlf/sources/` | One reader per outside source; if a source changes its format, fix it here |

## Being a good guest

- Requests identify the app honestly (`nhl-forecaster/0.1`) and carry no personal details.
- At most one request every 0.5 s to the NHL feed and to Kalshi, every 2 s to Daily Faceoff,
  every 1 s to MoneyPuck. Never faster than the NHL feed's own refresh (about 15–20 s) for the same page.
- Daily Faceoff: public pages only. Their robots.txt disallows `/api/`, and we never use it.
- Kalshi: public market data only (no account, no key, no trading).
- Data credit: [MoneyPuck](https://moneypuck.com) (expected goals),
  [Daily Faceoff](https://www.dailyfaceoff.com) (goalies, lines, injuries),
  [Kalshi](https://kalshi.com) (prediction-market prices), and the NHL.
  Personal, non-commercial use only.
