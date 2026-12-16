# NHL EDGE tracking stats: tested, not added

_Tested 16 Dec 2026 on every regular-season game from 2022‑23 to 15 Dec 2026._

The idea: the NHL's free EDGE stats come from puck and player tracking. They measure things
the shot data can't: how fast a team skates, how far, how much of the game it spends in each
zone, and how hard it shoots. Maybe they say something about how a team plays that its expected
goals miss.

## What EDGE offers, and the catch

`api-web.nhle.com/v1/edge/team-*` has team pages for every regular season since 2021‑22:
skating speed (bursts over 20 and 22 mph), distance skated, shots over 90 mph, shot locations,
and time in the offensive, neutral and defensive zones (even strength, power play, penalty
kill). There are also skater pages.

**The catch: every number is a season total up to today, with no dates.** You can't ask what a
team's zone time was on 1 November. A blind test can't use this season's totals for this
season's games, since that would let later games leak in. So the only fair test is to give each
game **each team's EDGE numbers from the season before**: complete, and published before the
game. Game-by-game data exists only for skating distance, and only for a team's last 10 games.

Two more snags. The NHL changed its units between seasons: shot-attempt differential is about
±0.15 before 2025‑26 and about ±4 per game since. Skating distance drops in 2024‑25, which looks
like a tracking change. So each number is turned into standard deviations from that season's
league average before use.

## How it was checked

The same way as [STYLE.md](STYLE.md). A small logistic model sits on top of the current
model's blind chance, and each season's weights are fitted on earlier seasons only. It is scored
against the same small model without the EDGE numbers, so recalibration alone earns nothing. The
numbers go in as home minus away. Games: 2022‑23 → 15 Dec 2026, 5,794 in all. The first season
only trains, so 4,482 games are scored (2023‑24 onward). Lower log loss is better.

These tests have less data than the style tests (about 4,500 games, not 10,300). A gain as big
as the luck fade's (−0.0007) would show up here at only about 1.5–2 standard errors.

## Results

Change in log loss (negative is better), ± one standard error, with the per-season changes for
2023‑24, 2024‑25, 2025‑26 and 2026‑27 so far:

| EDGE number (last season) | Change | Per season |
|---|---|---|
| Speed bursts over 20 mph per game | +0.0001 ± 0.0002 | −0.0001, +0.0005, −0.0001, +0.0005 |
| Speed bursts over 22 mph per game | −0.0001 ± 0.0001 | 0.0000, 0.0000, −0.0002, −0.0003 |
| **Distance skated per game** | **−0.0005 ± 0.0004** | −0.0004, −0.0006, −0.0005, −0.0004 |
| Shots over 90 mph per game | +0.0004 ± 0.0003 | |
| Share of shots from high danger | +0.0002 ± 0.0002 | |
| Shooting % | +0.0006 ± 0.0003 | |
| Even-strength offensive zone time | +0.0004 ± 0.0004 | |
| Even-strength defensive zone time | +0.0005 ± 0.0004 | |
| Neutral zone time | −0.0002 ± 0.0002 | |
| Power play offensive zone time | +0.0004 ± 0.0003 | |
| Penalty kill defensive zone time | −0.0001 ± 0.0005 | |
| Shot-attempt differential | +0.0002 ± 0.0002 | |
| Zone time, both ends | +0.0002 ± 0.0005 | |
| Speed and distance | +0.0003 ± 0.0005 | |
| Power play and penalty kill zone time | +0.0004 ± 0.0006 | |
| Distance and bursts over 22 mph | −0.0005 ± 0.0004 | −0.0003, −0.0006, −0.0006, −0.0006 |
| All eleven (neutral zone left out: the three zones add to 100%) | +0.0026 ± 0.0014 (overfits) | |

The zone-time numbers track the model closely (correlation 0.6 with its pick), and on their
own they predict results better than anything else here. But the model already knows them: once
the model's chance is in, they add nothing.

**Distance skated** is the one lead. Teams that skated more per game last season did a little
worse than the model expected, by about 1 point of win chance per standard deviation, in all
four seasons. The sign is steady, but the size is only about 1.2 standard errors, short of the
bar an idea has to clear to be added. One reading: a team
that skates more is chasing the puck. It isn't added. It's worth checking again once 2026‑27 is
complete, when there will be a fifth season.

## What it means

Last season's EDGE numbers add nothing reliable to the model, though distance skated leans the
right way. That fits STYLE.md. What a team does shows up in its expected goals, and the ratings
learn from those game by game.

What this test can't answer is whether **this season's** EDGE numbers help. Last season's are
stale: rosters change and coaches change systems. EDGE keeps no dated history, so a fair test
of up-to-date numbers needs snapshots saved day by day from now on. By the end of 2026‑27 that
would give about four months of games to test.

## Saving EDGE from now on

Since 16 Dec 2026 the app saves every team's EDGE totals each morning (`edge_daily`, from
10:00 ET once all of the previous night's games are over; nothing on days after no games). Each
row says which day's games it includes (`through_date`) and how many games the team had played
by then. The difference between two rows is what those days' games added. That gives
game-by-game history that is fair to test with: a game sees only rows through the day before.
The NHL's units change between seasons, so compare teams within a season, never across.
