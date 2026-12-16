# Special teams, style, matchups and finishing: tested, not added

_Tested 15 Dec 2026 on every regular-season game from 2016‑17 to 14 Dec 2026._

The idea: the pre-game model rates each team with one attack and one defence number, learned
from all-situation expected goals, plus goalies and tonight's skaters. Hockey people talk about
much more: power play, discipline, how a team creates chances (rush, cycle, rebounds, point
shots), how styles match up, and who can finish. Each was built from data the app already has
and checked blind against the model as it is.

## How each idea was checked

- **Data:** MoneyPuck's team game-by-game file (5-on-5, 5-on-4 and 4-on-5 expected goals and
  ice time), MoneyPuck's every-shot files since 2015 (where each chance came from), and
  MoneyPuck's player seasons.
- **Before each game:** every number uses only games before that day. Team numbers fade over
  past games and are shrunk toward the league.
- **The test:** a small logistic model on top of the current model's blind chance, with each
  season's weights fitted on earlier seasons only. It is scored against the same small model
  without the new numbers, so recalibration alone earns nothing. The result is the change in
  log loss per game over 2018‑19 → 2026‑27 (about 10,300 games). Negative is better, and ± is
  one standard error.
- **Positive control:** take the model without its luck fade (a change known to help) and offer
  the test each team's recent goals minus expected goals. It finds **−0.0005 ± 0.0002**, better
  in 8 of 9 seasons, against −0.0007 for the real luck fade. So an effect that size would show.

## Results

| Idea | What was offered | Change in log loss per game |
|---|---|---|
| Special teams | Tonight's expected power-play goal difference: my penalties drawn × their penalties taken, my power play × their penalty kill | +0.0001 ± 0.0001 |
| Discipline | Penalty minutes drawn minus taken | +0.0002 ± 0.0002 |
| Even strength | 5-on-5 expected goals for minus against | +0.0001 ± 0.0001 |
| All three | | +0.0003 ± 0.0002 |
| Rush | Share of a team's chances (for, and allowed) off the rush | +0.0001 ± 0.0002 |
| Rebounds | The same for rebounds | +0.0002 ± 0.0003 |
| Turnovers | Chances within 5 s of a giveaway or takeaway (forecheck) | +0.0002 ± 0.0001 |
| Point shots | From 45 ft or more | +0.0001 ± 0.0002 |
| Tips and deflections | | +0.0002 ± 0.0001 |
| **Style matchup** | Tonight's 5-on-5 chances built type by type (my rush × their rush allowed, …) minus the same from totals: the part one attack × one defence number can't see | +0.0000 ± 0.0002 |
| All style numbers | | +0.0009 ± 0.0004 (overfits) |
| Finishing | Tonight's skaters' goals above expected over the two seasons before, shrunk | −0.0002 ± 0.0003 |
| Top scorers' finishing | The same, each team's top six by expected goals | −0.0004 ± 0.0003 (better in 6 of 9 seasons, worse in 3 of the last 4) |

One more: ratings that learn special-teams chances at part weight, since power plays depend on
how many penalties are called. At ¾ weight: +0.0001 ± 0.0001; ½: +0.0003 ± 0.0001; ¼:
+0.0005 ± 0.0002. Full weight, as the model has it, is best.

## What it means

The model's attack and defence numbers already carry what these describe. A team with a strong
power play, or one that wins off the rush, scores more expected goals, and the ratings learn
that. Splitting the numbers up only adds noise. Style against style, the most hockey-like idea,
showed nothing at all. Finishing talent is the only one leaning the right way. It's worth
checking again at the end of the season, not worth adding now.

What free data can't show is true tactics: forecheck systems, zone entries and exits, passing.
That needs tracking data. The NHL's free EDGE stats (skating speed, zone time) were tested
next: [EDGE.md](EDGE.md).
