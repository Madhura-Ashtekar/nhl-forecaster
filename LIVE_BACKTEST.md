# Live win chance: backtest

_Written 2026-12-15T04:31:32Z by `python3 -I run.py backtest-live`._

How it's judged: at the start of every minute of regulation of every regular-season game, the home team's chance of winning (overtime and shootouts included) against who actually won. In-game factors are learned from 2015‑16 → 2020‑21; settings are chosen on 2016‑17 → 2020‑21; 2021‑22 → 2025‑26 is the test, untouched. Lower log loss is better.

## Does each part earn its place?

| Version | Test log loss | This season |
|---|---:|---:|
| Pre-game chance only (ignores the score) | 0.6615 | 0.6559 |
| Score and time; both teams equal | 0.5079 | 0.5088 |
| + pre-game team strength (M2) | 0.4922 | 0.4926 |
| + power plays, 5‑on‑3s, pulled goalies | 0.4921 | 0.4925 |

Each step vs. the one before (change in log loss per game; negative = better; ± one standard error):

| Step | Test | This season |
|---|---:|---:|
| + pre-game team strength (M2) | -0.01570 ± 0.00190 | -0.01615 ± 0.00617 |
| + power plays, 5‑on‑3s, pulled goalies | -0.00005 ± 0.00004 | -0.00014 ± 0.00015 |

Power plays and pulled goalies only matter while they're on, so averaged over every minute they look small. In the 71,274 moments with a team short-handed, at 4‑on‑4 or with a goalie pulled, they change log loss by -0.00031 ± 0.00024.

Tested and left out (14 Dec 2026):

- **Uncertain team strength**: averaging the play-out over each team being a little stronger or weaker than predicted (sigma, on the log scale of scoring). No help on the tuning seasons, so it's off:

  | sigma | Tuning log loss (every 3rd minute) |
  |---:|---:|
  | 0.0 | 0.50043 ← chosen |
  | 0.1 | 0.50046 |
  | 0.15 | 0.50052 |
  | 0.2 | 0.50063 |
  | 0.25 | 0.50083 |

- **In-game shots nudging each team's scoring rate**: worse at every strength tried (+0.0100 ± 0.0027 log loss with a strong nudge, +0.0003 ± 0.0006 with a weak one). Trailing teams shoot more, so shots point the wrong way.
- **Re-weighting the matchup by the goals so far**: no better than the plain matchup on the tuning seasons.

## Calibration (test seasons)

When it said X%, how often did the home team win?

| Said | Average said | Happened | Moments |
|---|---:|---:|---:|
| 0–10% | 3.5% | 3.3% | 38,534 |
| 10–20% | 15.0% | 16.8% | 25,211 |
| 20–30% | 25.0% | 25.9% | 27,647 |
| 30–40% | 35.1% | 35.5% | 29,263 |
| 40–50% | 45.5% | 44.6% | 47,506 |
| 50–60% | 54.8% | 54.1% | 58,742 |
| 60–70% | 64.7% | 64.9% | 40,874 |
| 70–80% | 75.0% | 73.9% | 36,585 |
| 80–90% | 85.0% | 84.5% | 34,021 |
| 90–100% | 96.7% | 96.2% | 55,217 |

Worst bucket: 1.7 points off (scope: within ±3).

## Common states (test seasons)

| State | Whose chance | Said | Happened | Moments |
|---|---|---:|---:|---:|
| Tied, start of the 3rd | home | 52.4% | 50.2% | 1,432 |
| Tied, 10 minutes left | home | 51.6% | 51.5% | 1,304 |
| Home up 1, 10 minutes left | home | 83.4% | 83.0% | 1,158 |
| Away up 1, 10 minutes left | home | 18.8% | 20.3% | 1,042 |
| Home up 1, 2 minutes left | home | 92.1% | 92.7% | 1,078 |
| Away up 1, 2 minutes left | home | 8.7% | 8.4% | 1,017 |
| Home up 2, 5 minutes left | home | 98.3% | 98.2% | 782 |
| Power play (5‑on‑4), tied, 3rd period | team on the power play | 53.6% | 51.5% | 3,415 |
| 5‑on‑3, any score | team with two extra | 52.3% | 50.5% | 1,168 |
| Goalie pulled, down by 1 | team that pulled it | 8.5% | 6.9% | 1,972 |
| Goalie pulled, down by 2 | team that pulled it | 1.1% | 0.6% | 2,116 |

## Overtime

Who wins once regulation ends tied (1,459 test-season games):

| Split | Log loss |
|---|---:|
| M2's overtime split | 0.6885 |
| Refit on past overtimes | 0.6894 |
| Coin flip | 0.6931 |

The live model uses its refit (home edge -0.088, strength weight 0.88). Since 14 Dec M2's split is also fitted on past overtimes, so the two agree at puck drop; before that it was tuned against the whole-game score and was too sure of the favourite in overtime (log loss 0.7163).

## Test case: Anaheim 4 – Toronto 3, 13 Dec 2026 (scope 3d)

Toronto at home. Toronto's chance just after each moment:

| Moment | ANA–TOR | Toronto |
|---|---|---:|
| Puck drop | 0–0 | 52% |
| 1st 19:11: Goal TOR | 0–1 | 68% |
| 1st 19:34: Goal ANA | 1–1 | 52% |
| 2nd 00:35: Goal ANA | 2–1 | 35% |
| 2nd 16:36: Penalty TOR | 2–1 | 25% |
| 2nd 16:40: Penalty TOR | 2–1 | 21% |
| 2nd 18:26: Goal ANA | 3–1 | 12% |
| 3rd 07:43: Goal TOR | 3–2 | 22% |
| 3rd 09:35: Goal TOR | 3–3 | 50% |
| 3rd 13:51: Goal ANA | 4–3 | 15% |
| 3rd 19:13: TOR pulls the goalie | 4–3 | 9% |

What the scope asks: a sharp move toward Anaheim on the 5‑on‑3 before the goal; Toronto back near even at 3–3; a steep drop after the 13:51 goal. See the rows above.

## Against the bookmakers' live odds

Each time the bookmakers changed their in-game moneyline (their margin taken out), the live model's chance at the same moment, replayed from the play-by-play. So far: 13 moments in 4 finished games (1 left out: past the final whistle, or the logged score didn't match the play-by-play). Too few games to say which is better yet; this grows every game night.

- Average gap between the two: 3.1 points
- Log loss on these moments: model 0.652, bookmakers 0.625 (moments within a game aren't independent)

| Game | When | Score | Model (home) | Bookmakers (home) |
|---|---|---|---:|---:|
| TBL @ STL | 3rd, 06:40 left | 7–2 | 0% | 5% |
| BUF @ OTT | 1st, 04:48 left | 0–2 | 86% | 83% |
| BUF @ OTT | 2nd, 06:35 left | 1–2 | 80% | 74% |
| BUF @ OTT | 2nd, 00:44 left | 2–3 | 80% | 76% |
| BUF @ OTT | 3rd, 05:24 left | 3–3 | 53% | 53% |
| FLA @ PHI | 1st, 07:43 left | 0–0 | 50% | 49% |
| FLA @ PHI | 1st, 01:03 left | 0–1 | 67% | 64% |
| FLA @ PHI | 2nd, 05:33 left | 1–3 | 88% | 82% |
| FLA @ PHI | 3rd, 19:49 left | 1–3 | 91% | 85% |
| FLA @ PHI | 3rd, 04:35 left | 3–3 | 48% | 47% |
| EDM @ MTL | 1st, 08:36 left | 0–1 | 68% | 67% |
| EDM @ MTL | 2nd, 08:30 left | 1–4 | 95% | 93% |
| EDM @ MTL | 2nd, 04:27 left | 1–4 | 96% | 95% |

## In-game factors learned

- 5‑on‑5: scores at 0.90× the average rate
- Power play (5‑on‑4): scores at 2.60× the average rate
- Short-handed (4‑on‑5): scores at 0.34× the average rate
- 5‑on‑3: scores at 6.35× the average rate
- 4‑on‑4: scores at 1.04× the average rate
- Own goalie pulled: scores at 3.76× the average rate
- Other team's goalie pulled (empty net): scores at 8.61× the average rate
