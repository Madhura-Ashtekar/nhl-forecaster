# Pre-game backtest (M2)

_Generated 2026-12-15T22:36:31Z by `python3 -I run.py backtest`._

Walk-forward: every prediction uses only games from earlier dates. Settings were tuned on 2016‑17 → 2020‑21 and then frozen. Only regular-season games are scored. Lower log loss and Brier are better.

## Test seasons: 2021‑22 → 2025‑26

| Model | Games | Log loss | Brier | Picked the winner |
|---|---:|---:|---:|---:|
| M2: team + starting goalies | 6,560 | 0.6605 | 0.2342 | 59.6% |
| M1: team model | 6,560 | 0.6630 | 0.2354 | 59.6% |
| Elo | 6,560 | 0.6664 | 0.2370 | 58.8% |
| Home team always 54.6% | 6,560 | 0.6905 | 0.2487 | 53.7% |

## This season so far (2026‑27)

| Model | Games | Log loss | Brier | Picked the winner |
|---|---:|---:|---:|---:|
| M2: team + starting goalies | 535 | 0.6526 | 0.2306 | 60.6% |
| M1: team model | 535 | 0.6607 | 0.2343 | 59.6% |
| Elo | 535 | 0.6663 | 0.2370 | 58.7% |
| Home team always 54.6% | 535 | 0.6942 | 0.2505 | 51.8% |

## Does M2 beat M1?

Change in log loss per game, M2 minus M1 (negative = M2 better), with its standard error. A change smaller than about two standard errors could be luck.

| Games | Change | ± | Verdict |
|---|---:|---:|---|
| Test seasons (6,560) | -0.00251 | 0.00084 | better |
| This season (535) | -0.00812 | 0.00315 | better |
| Test seasons: the 10% of games where tonight's goalies moved M2 most (656) | -0.00350 | 0.00399 | better, but within luck |

- Tonight's goalies vs. each team's usual ones moved M2's win chance by 1.2 points on average; by 2 points or more in 18.4% of games, and by 4 or more in 2.9%.
- Tonight's skaters vs. each team's usual lineup moved M2's win chance by 1.8 points on average; by 2 points or more in 36.2% of games, and by 4 or more in 8.4%.

### Does each part earn its place?

How much worse M2 does with one part switched off (log loss per game; positive = the part helps). Scope section 6: a part that doesn't help is dropped.

| Part | Seasons | Games | Without it | ± |
|---|---|---:|---:|---:|
| Starting goalies | Test | 6,560 | +0.00019 | 0.00040 |
| Starting goalies | This season | 535 | +0.00181 | 0.00125 |
| Lineups | Test | 6,560 | +0.00231 | 0.00073 |
| Lineups | This season | 535 | +0.00623 | 0.00279 |
| Long lineup memory (vs. 0.95) | Test | 6,560 | +0.00086 | 0.00043 |
| Long lineup memory (vs. 0.95) | This season | 535 | +0.00291 | 0.00160 |

Tested and left out (14 Dec 2026), because neither helped on the tuning seasons:

- **Power play / penalty kill, team level**: goals split into even-strength and power-play parts, each team's power play matched against the other's penalty kill. Change on the test seasons: +0.00000 ± 0.00002 at every setting tried. The team ratings already carry it.
- **Power play / penalty kill, player level**: each skater's on-ice vs. off-ice expected goals on the power play and penalty kill, added to his lineup value. Best setting: tuning seasons −0.00001, test −0.00013 ± 0.00007, this season +0.00009 ± 0.00033. Too small and too uncertain to keep (settings `l_pp`, `l_pk` stay 0).
- Special teams are still shown on the **Team** screen: who is on each unit and each player's power-play and penalty-kill numbers.

Changed on 15 Dec 2026: **lineup memory** (`l_usage`). Tonight's skaters used to be measured against roughly the team's last 20 games (0.95, the highest value the tuning tried). A regular out for weeks faded out of that usual lineup, so his absence was only partly counted: after 13 games out, MacKinnon counted as half a regular. The values tried now go up to 0.9995, and tuning on 2016‑21 picked 0.999 (a game counts half after about 693 team games; 0.998 to 0.9995 all score within 0.0001 of each other, 0.9998 is worse). The row above shows what going back to 0.95 would cost. That long-memory lineup is a baseline the team ratings learn around, so everything the app shows as "vs. usual" (the lineup line, the Missing list, the trust flags, and the "moved M2" line above) still compares tonight's skaters with the recent regulars (about the last 20 games), and so does the model when no lineup is known.

## By season (log loss)

| Season | Games | M2 | M1 | Elo | Home team always 54.6% | M2 picked |
|---|---:|---:|---:|---:|---:|---:|
| 2021‑22 | 1,312 | 0.6417 | 0.6475 | 0.6518 | 0.6907 | 63.3% |
| 2022‑23 | 1,312 | 0.6567 | 0.6570 | 0.6605 | 0.6931 | 61.1% |
| 2023‑24 | 1,312 | 0.6589 | 0.6602 | 0.6605 | 0.6898 | 60.4% |
| 2024‑25 | 1,312 | 0.6591 | 0.6630 | 0.6675 | 0.6858 | 59.9% |
| 2025‑26 | 1,312 | 0.6862 | 0.6873 | 0.6917 | 0.6933 | 53.1% |
| 2026‑27 | 535 | 0.6526 | 0.6607 | 0.6663 | 0.6942 | 60.6% |

## Calibration: when M2 said X%, did the home team win X% of the time?

Test seasons. The goal (scope section 6) is every bucket within ±3 points; small buckets are noisy, so the ± column shows the normal range from luck alone.

| Home win chance | Games | Model said | Happened | Gap | ± from luck |
|---|---:|---:|---:|---:|---:|
| 10–20% | 1 | 19.5% | 0.0% | -19.5 | 79.3 |
| 20–30% | 101 | 27.0% | 34.7% | +7.6 | 8.8 |
| 30–40% | 598 | 36.2% | 33.3% | -2.9 | 3.9 |
| 40–50% | 1,561 | 45.5% | 45.2% | -0.4 | 2.5 |
| 50–60% | 2,214 | 54.9% | 53.0% | -1.9 | 2.1 |
| 60–70% | 1,497 | 64.4% | 64.1% | -0.2 | 2.5 |
| 70–80% | 540 | 73.7% | 76.9% | +3.2 | 3.8 |
| 80–90% | 48 | 82.5% | 77.1% | -5.4 | 11.0 |

## How often the pick won, by confidence

| Band | Games | Model said | Pick won |
|---|---:|---:|---:|
| Toss-up (50–55%) | 2,033 | 52.5% | 49.7% |
| Lean (55–60%) | 1,742 | 57.4% | 58.5% |
| Favourite (60–67%) | 1,679 | 63.2% | 63.8% |
| Strong favourite (67–100%) | 1,106 | 72.0% | 72.9% |

## Overtime

- Predicted share of games going to overtime: 21.5%; actual: 22.2%.
- 3-way regulation result (home / overtime / away) log loss: 1.0347 (guessing the average rates every game: 1.0669).
- Who wins once it's tied after regulation: a curve in the two teams' scoring rates, fitted on the tuning seasons' overtimes (home edge -0.071, strength weight 0.88). On the test seasons' 1,459 overtimes: log loss 0.6888, vs. 0.6931 for a coin flip. Home teams won 52.4% of them.
- Until 14 Dec this split was searched with the other settings against the whole-game score. That pushed it to strength weight 3.0 and home edge −0.3: log loss 0.7163 on the same overtimes, worse than a coin flip. Fitting it on overtimes instead made no measurable difference to the whole-game score (+0.00017 ± 0.00054 per game on the test seasons, with the other settings unchanged), and the pre-game chance now agrees with the live model's at puck drop.
- For daily use the split is refitted on every completed season (3,035 overtimes): home edge -0.034, strength weight 0.79.

## Tuned settings

```json
{
  "m2": {
    "xg_weight": 0.3,
    "k": 0.008,
    "k_early": 0.0,
    "early_games": 15,
    "carry": 1.0,
    "home": 0.09,
    "b2b": 0.05,
    "k_level": 0.0005,
    "tie_boost": 1.3,
    "ot_skill": 0.8765,
    "ot_home": -0.0714,
    "luck_games": 0,
    "luck_c": 0.0,
    "g_weight": 1.5,
    "g_prior": 400.0,
    "g_memory": 200,
    "g_new": -0.03,
    "g_usage": 0.98,
    "l_alpha": 0.015,
    "l_beta": 0.75,
    "l_shrink": 1000.0,
    "l_new": 0.0,
    "l_usage": 0.999,
    "l_pp": 0.0,
    "l_pk": 0.0,
    "l_st_shrink": 200.0
  },
  "team_v1": {
    "xg_weight": 0.3,
    "k": 0.008,
    "k_early": 0.0,
    "early_games": 15,
    "carry": 1.0,
    "home": 0.09,
    "b2b": 0.05,
    "k_level": 0.0005,
    "tie_boost": 1.3,
    "ot_skill": 0.9391,
    "ot_home": -0.0739,
    "luck_games": 0,
    "luck_c": 0.0
  },
  "elo": {
    "k": 7,
    "home": 35,
    "carry": 0.8
  },
  "home_rate": 0.5463
}
```

## Caveats

- In the test seasons the pick won 0.2 points less often than the model said, on average across the bands (tuning seasons: 1.2 points more often). The model wasn't adjusted for this: that would mean tuning on the test seasons. The report card (M5) keeps watching it on this season's games.
- The backtest knows who actually started in goal and who dressed. Live predictions only know Daily Faceoff's projected or confirmed starter and projected lineup. Measured on the test seasons (15 Dec 2026): with each team's previous-game lineup and usual goalies, M2 scores about 0.6615 (lead over M1 about 0.0016 instead of 0.0025); with no lineup at all, about 0.6631, no better than M1.
- The test seasons have been used for several decisions since they were first scored (keeping settings, the overtime split, the lineup memory), so they flatter the model a little. ROLLING.md scores a procedure seasons ahead; the saved predictions, stamped with a settings version, are the clean check from here on.
- The live model adds this season's pick from ROLLING.md (the luck fade) on top of the settings in this report.
- Skater values come from the two seasons before each game's season (MoneyPuck), so rookies and players who were hurt last season count as 'no record'.
- MoneyPuck's expected-goals model was built using these same seasons, so the test seasons aren't perfectly unseen. The effect should be small.
- No bookmakers' odds for past seasons (free sources only). Comparison with the market starts from 13 Dec 2026, when logging began.
