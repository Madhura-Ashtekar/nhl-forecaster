# The model vs. the market (Kalshi)

_Written by `python3 -I run.py kalshi` on 2026-12-15._

Kalshi is a regulated prediction market whose NHL game-winner contracts (overtime and shootouts included) trade up to puck drop. Its price is the crowd's win chance. This compares it with the model on every regular-season game since 2025–26 that has a Kalshi price, 1847 games.

The model's numbers are blind and walk-forward: each day predicted before any of its results was known, with settings tuned on 2016–21 plus what re-tuning picked for each season from the seasons before it (ROLLING.md): 2025–26: luck fade 20 games, 0.1; 2026–27: home ice 0.07 + luck fade. The market price is the middle of the best bid and ask in the hour before the scheduled start ("6 h": six hours before). Log loss: lower is better; a coin flip scores 0.693.

## Head to head

| Method | Season | Games | Picks right | Log loss | Brier |
|---|---|---:|---:|---:|---:|
| **Kalshi, the hour before** | 2025–26 | 1312 | 730 (55.6%) | 0.6818 | 0.2445 |
| **Kalshi, the hour before** | 2026–27 | 535 | 331 (61.9%) | 0.6481 | 0.2283 |
| **Kalshi, the hour before** | both | 1847 | 1061 (57.4%) | 0.6721 | 0.2398 |
| **Model, puck drop** | 2025–26 | 1312 | 694 (52.9%) | 0.6856 | 0.2463 |
| **Model, puck drop** | 2026–27 | 535 | 324 (60.6%) | 0.6508 | 0.2297 |
| **Model, puck drop** | both | 1847 | 1018 (55.1%) | 0.6755 | 0.2414 |
| Kalshi, 6 h before | 2025–26 | 1312 | 732 (55.8%) | 0.6818 | 0.2445 |
| Kalshi, 6 h before | 2026–27 | 535 | 334 (62.4%) | 0.6490 | 0.2287 |
| Kalshi, 6 h before | both | 1847 | 1066 (57.7%) | 0.6723 | 0.2399 |
| Model, morning | 2025–26 | 1312 | 706 (53.8%) | 0.6869 | 0.2469 |
| Model, morning | 2026–27 | 535 | 330 (61.7%) | 0.6544 | 0.2314 |
| Model, morning | both | 1847 | 1036 (56.1%) | 0.6775 | 0.2424 |
| Team-only model (M1) | 2025–26 | 1312 | 713 (54.3%) | 0.6873 | 0.2470 |
| Team-only model (M1) | 2026–27 | 535 | 317 (59.3%) | 0.6610 | 0.2345 |
| Team-only model (M1) | both | 1847 | 1030 (55.8%) | 0.6797 | 0.2434 |
| Elo | 2025–26 | 1312 | 693 (52.8%) | 0.6917 | 0.2491 |
| Elo | 2026–27 | 535 | 314 (58.7%) | 0.6663 | 0.2370 |
| Elo | both | 1847 | 1007 (54.5%) | 0.6843 | 0.2456 |
| Home team always | 2025–26 | 1312 | 685 (52.2%) | 0.6933 | 0.2501 |
| Home team always | 2026–27 | 535 | 277 (51.8%) | 0.6942 | 0.2505 |
| Home team always | both | 1847 | 962 (52.1%) | 0.6936 | 0.2502 |

- **Puck drop:** the model's log loss minus the market's is **+0.0034 per game (± 0.0020)** over 1847 games (the market is ahead, within the noise).
- **Games starting on the hour only** (there the price is from the hour just before puck drop; for a :30 start it's 30–45 minutes earlier): +0.0029 (± 0.0021) over 1542 games (the market is ahead, within the noise).
- **Morning vs. 6 h before:** +0.0052 (± 0.0020) over 1847 games (the market is better).
- For scale: the model's whole lead over Elo on the test seasons is about 0.004 per game.

## When they disagree

In 163 games (8.8%) the model and the market were 7 points or more apart. The team the model rated higher than the market won 69 of them (42.3%). Log loss there: model minus market +0.0226 (± 0.0144).

Average gap between the two: 3.3 points; they picked the same winner in 1582 of 1847 games.

## Does blending help?

The blend works on the log-odds of each: (1 − w) × market + w × model. The weight is chosen on one season and scored on the other, so the scores are fair.

| Weight chosen on | w | Scored on | Games | Blend log loss | Market alone | Blend minus market |
|---|---:|---|---:|---:|---:|---|
| 2025–26 | 0.00 | 2026–27 | 535 | 0.6481 | 0.6481 | -0.0000 ± 0.0000 |
| 2026–27 | 0.05 | 2025–26 | 1312 | 0.6818 | 0.6818 | +0.0000 ± 0.0001 |

Best weight on both seasons together (in-sample, for reference): w = 0.00.

Chosen on either season, the model's weight is close to zero: mixed with the market's price, the model adds nothing the market doesn't already know. Its value is in explaining a number (goalies, lineups, luck), not in beating the market. What the market did teach it: a smaller home edge (ROLLING.md, "Taught by the market").

## Calibration: when each said X%, how often did that team win?

Grouped by the favourite's chance.

| Favourite's chance | Market: games | Market said | Won | Model: games | Model said | Won |
|---|---:|---:|---:|---:|---:|---:|
| 50–55% | 644 | 52.5% | 51.1% | 723 | 52.5% | 47.6% |
| 55–60% | 581 | 57.3% | 55.4% | 516 | 57.4% | 52.3% |
| 60–65% | 363 | 62.3% | 63.4% | 339 | 62.2% | 64.0% |
| 65–70% | 153 | 67.0% | 62.7% | 167 | 66.9% | 65.9% |
| 70–100% | 106 | 73.6% | 79.2% | 102 | 73.8% | 75.5% |

## Caveats

- The model's settings were tuned on 2016–21 and its menu of variants was written after looking at seasons that include these, so the model side is, if anything, flattered.
- Neither pair knows exactly the same things. At puck drop the model knows who actually dressed and started (from the box score); the market's price an hour before usually knows the starting goalies but not always the scratches. In the morning pair the model uses each team's usual goalies and last lineup, while the market six hours before often already knows the confirmed starters. So the first pair leans the model's way and the second the market's.
- Kalshi's mid price has no bookmaker margin to remove, but a thin book can sit a point or two off; games whose spread was wider than 10 cents are left out.
- Two seasons is about 1,800 games: enough to see a gap of 0.005 per game, not 0.001.
