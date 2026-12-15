# Season-odds backtest (M4)

_Generated 2026-12-15T05:05:37Z by `python3 -I run.py backtest-season`._

Each past season is replayed from ten dates (the 1st and 15th of each month, Nov → Mar). From each date the model knows only the games before it, simulates the rest of the season and the playoffs, and is scored on what happened. Settings tuned on 2016‑17 → 2018‑19, judged on 2021‑22 → 2025‑26 (2019‑20 and 2020‑21 had other formats).

## Test seasons: all ten dates

Per team per date. Lower log loss and Brier are better; "inside the range" should be about 80%.

| Method | Made the playoffs: log loss | Brier | Won the division: Brier | Points: error (RMS) | Actual points inside the 10–90% range | Points log score |
|---|---:|---:|---:|---:|---:|---:|
| Model, tuned | 0.3313 | 0.1062 | 0.0612 | 8.0 | 81% | 3.399 |
| Model, best constant drift (0.04/0.16/0.0) | 0.3308 | 0.1059 | 0.0612 | 8.0 | 81% | 3.401 |
| Model, no uncertainty | 0.3399 | 0.1070 | 0.0609 | 8.0 | 72% | 3.465 |
| Standings + luck only | 0.3680 | 0.1195 | 0.0638 | 10.7 | 55% | 4.006 |
| Points pace (points per game so far × games) | – | – | – | 11.2 | – | – |

## By start date (made the playoffs, log loss; points error)

| From | Model, tuned | Model, best constant drift (0.04/0.16/0.0) | Model, no uncertainty | Standings + luck only | Points error, model | Points error, pace |
|---|---:|---:|---:|---:|---:|---:|
| 1 Nov | 0.4811 | 0.4797 | 0.5141 | 0.5825 | 11.7 | 22.0 |
| 15 Nov | 0.4365 | 0.4358 | 0.4511 | 0.5319 | 10.7 | 16.9 |
| 1 Dec | 0.3795 | 0.3785 | 0.3846 | 0.4482 | 9.4 | 12.1 |
| 15 Dec | 0.3603 | 0.3598 | 0.3696 | 0.3914 | 8.8 | 9.9 |
| 1 Jan | 0.3368 | 0.3372 | 0.3437 | 0.3647 | 7.8 | 8.4 |
| 15 Jan | 0.3066 | 0.3054 | 0.3105 | 0.3224 | 6.9 | 7.3 |
| 1 Feb | 0.2927 | 0.2903 | 0.2963 | 0.2985 | 6.1 | 6.4 |
| 15 Feb | 0.3032 | 0.3021 | 0.3121 | 0.2998 | 5.9 | 6.2 |
| 1 Mar | 0.2429 | 0.2425 | 0.2446 | 0.2506 | 4.9 | 5.1 |
| 15 Mar | 0.1733 | 0.1767 | 0.1722 | 0.1901 | 4.2 | 4.1 |

## Calibration: when the model said X% to make the playoffs

Test seasons, all dates, tuned model.

| Said | Team-dates | Average said | Made it |
|---|---:|---:|---:|
| 0–10% | 384 | 2.3% | 3.4% |
| 10–20% | 135 | 14.9% | 15.6% |
| 20–30% | 107 | 24.5% | 20.6% |
| 30–40% | 106 | 35.1% | 32.1% |
| 40–50% | 77 | 44.9% | 44.2% |
| 50–60% | 84 | 55.4% | 57.1% |
| 60–70% | 72 | 64.0% | 62.5% |
| 70–80% | 92 | 75.5% | 68.5% |
| 80–90% | 135 | 85.3% | 89.6% |
| 90–100% | 408 | 97.0% | 97.8% |

## The Cup, from 15 December

| Season | Champion | Its Cup chance | Model's favourite |
|---|---|---:|---|
| 2021‑22 | COL | 18.6% | COL 18.6% |
| 2022‑23 | VGK | 4.5% | BOS 12.9% |
| 2023‑24 | FLA | 3.9% | VGK 13.0% |
| 2024‑25 | FLA | 9.8% | EDM 16.1% |
| 2025‑26 | CAR | 7.1% | COL 22.0% |

Across all test dates the champion's average Cup chance was 9.7% (32 equal teams: 3.1%).

## Playoff series (scope M6)

Every playoff series in these 8 seasons (120), with the model's chance from the ratings at the end of the regular season.

| Method | Log loss |
|---|---:|
| Model | 0.6376 |
| The team with home ice wins 60% (what happened) | 0.6730 |
| Coin flip | 0.6931 |

| Favourite's chance | Series | Said | Favourite won |
|---|---:|---:|---:|
| 50–60% | 62 | 54.7% | 50.0% |
| 60–70% | 41 | 63.8% | 65.9% |
| 70–80% | 17 | 72.9% | 88.2% |

Playoff games: home teams won 52.1% of 691; the model said 54.6% on average.

## Tuning (2016‑17 → 2018‑19)

Each team's strength vs. its rating now (sd) / how far it drifts by season end (sd), both on the log scale of the two teams' scoring rates / share of each team's gap to an average team gone by season end. "scaled": the drift is for a whole season and shrinks with the share of the season still to play (otherwise it is the same from any date). Sorted by the sum of the points log score and the playoffs log loss (lower is better).

| now / drift / shrink | Points log score | Playoffs: log loss | Brier | Points inside the 10–90% range |
|---|---:|---:|---:|---:|
| 0.04/0.16/0.0 | 3.3691 | 0.3330 | 0.1051 | 80% |
| 0.04/0.2/0.0 scaled | 3.3721 | 0.3332 | 0.1056 | 79% |
| 0.0/0.2/0.0 | 3.3677 | 0.3388 | 0.1071 | 82% |
| 0.04/0.24/0.0 scaled | 3.3716 | 0.3355 | 0.1066 | 80% |
| 0.0/0.24/0.0 scaled | 3.3733 | 0.3341 | 0.1062 | 80% |
| 0.08/0.12/0.0 | 3.3725 | 0.3359 | 0.1061 | 79% |
| 0.08/0.16/0.0 | 3.3714 | 0.3378 | 0.1067 | 82% |
| 0.0/0.16/0.0 | 3.3761 | 0.3343 | 0.1056 | 79% |
| 0.08/0.12/0.0 scaled | 3.3778 | 0.3328 | 0.1051 | 77% |
| 0.08/0.08/0.0 scaled | 3.3784 | 0.3326 | 0.1049 | 76% |
| … no uncertainty (0/0/0) | 3.4335 | 0.3327 | 0.1038 | 70% |

Chosen: now 0.04, drift 0.2 (over a whole season, scaled by the share left), shrink 0.0. Time-scaled drift is preferred when its best setting is within 0.005 of the best overall on the tuning objective: from November to March the two can't be told apart, and only the scaled one goes to zero as the season runs out, which late-season and playoff odds need.

## Notes

- Standings ties are broken by points, regulation wins, regulation + overtime wins and wins; after that a coin (head-to-head and goal difference aren't simulated).
- Past seasons have no Daily Faceoff lineups, so the backtest uses who dressed in each team's last game for its next 10 games; live runs use the latest projected lineup.
- Playoff series use each team's strength at the end of the simulated season, home ice in games 1, 2, 5 and 7, and overtime to the first goal.
