# Re-tuning every season

_Written by `python3 -I run.py backtest-rolling` on 2026-12-16._

`backtest` tunes the model once, on 2016-17 to 2020-21. This report tests a different procedure: each summer, try a short menu of variants of those settings and keep the one with the lowest log loss over all seasons so far. Every prediction is blind and walk-forward, and each season's pick uses only earlier seasons.

## Does it help?

Over 2021-22 to 2026-27 (7095 games), the picked variant changed log loss by **-0.0006 per game (± 0.0002)** compared with keeping today's settings all along (lower is better).

| Season | Picked (from the seasons before) | Change vs today's settings | Games |
|---|---|---|---|
| 2021-22 | on-ice impact 1.0 | -0.0004 | 1312 |
| 2022-23 | on-ice impact 1.0 | +0.0006 | 1312 |
| 2023-24 | luck fade 20 games, 0.1 | -0.0011 | 1312 |
| 2024-25 | luck fade 20 games, 0.1 | -0.0013 | 1312 |
| 2025-26 | luck fade 20 games, 0.1 | -0.0006 | 1312 |
| 2026-27 (so far) | luck fade 20 games, 0.1 | -0.0011 | 535 |

**In use for 2026-27:** home ice 0.07 + luck fade + market opening 0.5, taught by the market (next section). Picked on results, it would be luck fade 20 games, 0.1 (best over 2016-17 to 2025-26).

Caveat: the menu was written after earlier experiments had looked at the seasons since 2021-22 (the luck fade came from one), so this gain is an upper estimate. The fair check is the seasons still to come: this season after today, and next season.

## Taught by the market

Kalshi's closing prices exist from 2025-26 (`kalshi`, MARKET.md). A market price is a much less noisy target than a win or a loss, so for a season with market prices before it, the pick is the variant whose chances came closest to the market's (lowest cross-entropy; the menu above plus 14 combinations). Every variant's chances are still blind and walk-forward.

| Variant | 2025-26 (1312 games) | 2026-27 (535 games) |
|---|---|---|
| home ice 0.07 + luck fade + market opening 0.5 | 0.67568 | 0.66953 |
| home ice 0.07 + luck fade + market opening 0.25 | 0.67596 | 0.66943 |
| luck fade + market opening 0.5 | 0.67587 | 0.66984 |
| home ice 0.07 + luck fade + market opening 0.75 | 0.67573 | 0.67026 |
| home ice 0.07 + luck fade + carry 0.9 | 0.67651 | 0.66992 |
| home ice 0.07 + luck fade + carry 0.8 | 0.67654 | 0.66997 |
| home ice 0.07 + luck fade | 0.67659 | 0.67003 |
| home ice 0.05 + luck fade | 0.67676 | 0.67008 |
| today's settings | 0.67700 | 0.67063 |

Cross-entropy against the market's price, the 8 closest variants and today's settings (the market against itself would score its own entropy, the floor).

**Checked on 2026-27's results so far** (535 games): the market's pick (home ice 0.07 + luck fade + market opening 0.5) changed log loss by **-0.0029 per game (± 0.0024)** compared with the results rule's pick (luck fade 20 games, 0.1).

Backwards in time, as a second check: taught on 2026-27's prices, the market picks home ice 0.07 + luck fade + market opening 0.25; on 2025-26's results that changes log loss by -0.0019 (± 0.0008) against that season's results pick (luck fade 20 games, 0.1), over 1312 games.

**The market opening by itself**, against the same settings without it:
- 2025-26: -0.0012 per game (± 0.0005) over 1312 games (home ice 0.07 + luck fade + market opening 0.25 vs home ice 0.07 + luck fade)
- 2026-27 so far: -0.0019 per game (± 0.0022) over 535 games (home ice 0.07 + luck fade + market opening 0.5 vs home ice 0.07 + luck fade)

The carry variants are a fair rival: they pull every team toward average over the summer, with no market at all. Picking by closeness to the market favours any variant that borrows the market's own preseason view, so these results checks matter more than the cross-entropy table.

Caveat: the extra variants were written after seeing, on 2025-27, that the model rated home teams higher than the market did and fell furthest behind it in October (hence the market opening, preseason.py). The forward check is one part-season so far. Treat the gain as promising, not proven, until more of this season is in.

## Every variant, season by season

Log loss for today's settings; for every other variant, the change from it (negative = better).

| Variant | 16-17 | 17-18 | 18-19 | 19-20 | 20-21 | 21-22 | 22-23 | 23-24 | 24-25 | 25-26 | 26-27 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| today's settings | 0.6687 | 0.6667 | 0.6732 | 0.6774 | 0.6523 | 0.6420 | 0.6569 | 0.6589 | 0.6591 | 0.6862 | 0.6529 |
| xG weight 0.5 | +0.0010 | +0.0006 | -0.0003 | +0.0006 | +0.0007 | +0.0011 | -0.0005 | -0.0001 | -0.0002 | -0.0017 | -0.0011 |
| xG weight 0.7 | +0.0028 | +0.0020 | +0.0003 | +0.0022 | +0.0023 | +0.0031 | -0.0002 | +0.0007 | +0.0002 | -0.0027 | -0.0014 |
| xG weight 1.0 | +0.0069 | +0.0056 | +0.0030 | +0.0065 | +0.0065 | +0.0080 | +0.0017 | +0.0038 | +0.0024 | -0.0026 | -0.0003 |
| learning rate 0.006 | +0.0007 | -0.0002 | -0.0007 | -0.0001 | +0.0004 | +0.0004 | -0.0000 | -0.0011 | -0.0002 | +0.0001 | +0.0001 |
| learning rate 0.011 | -0.0001 | +0.0009 | +0.0012 | +0.0006 | -0.0000 | +0.0004 | +0.0006 | +0.0016 | +0.0006 | +0.0003 | +0.0003 |
| home ice 0.05 | +0.0016 | +0.0018 | -0.0001 | -0.0003 | +0.0001 | -0.0001 | -0.0011 | +0.0005 | +0.0019 | -0.0011 | -0.0015 |
| home ice 0.07 | +0.0006 | +0.0007 | -0.0002 | -0.0003 | -0.0001 | -0.0002 | -0.0008 | +0.0001 | +0.0008 | -0.0007 | -0.0010 |
| goalie weight 1.0 | -0.0000 | +0.0002 | +0.0001 | -0.0002 | +0.0000 | +0.0000 | -0.0002 | -0.0003 | +0.0002 | -0.0001 | +0.0005 |
| goalie weight 2.0 | +0.0001 | -0.0002 | -0.0000 | +0.0003 | +0.0000 | +0.0001 | +0.0003 | +0.0004 | -0.0001 | +0.0002 | -0.0004 |
| on-ice impact 0.5 | +0.0001 | -0.0000 | +0.0002 | -0.0002 | +0.0005 | +0.0005 | -0.0005 | +0.0001 | +0.0005 | +0.0006 | +0.0009 |
| on-ice impact 1.0 | -0.0001 | +0.0001 | -0.0001 | +0.0003 | -0.0004 | -0.0004 | +0.0006 | +0.0001 | -0.0003 | -0.0004 | -0.0007 |
| luck fade 20 games, 0.1 | +0.0003 | +0.0003 | -0.0003 | -0.0005 | +0.0005 | -0.0006 | -0.0008 | -0.0011 | -0.0013 | -0.0006 | -0.0011 |
| luck fade 20 games, 0.2 | +0.0012 | +0.0012 | +0.0000 | -0.0005 | +0.0017 | -0.0006 | -0.0011 | -0.0017 | -0.0020 | -0.0006 | -0.0018 |
| luck fade 10 games, 0.1 | +0.0005 | -0.0012 | +0.0000 | -0.0002 | +0.0015 | -0.0003 | -0.0006 | -0.0003 | -0.0021 | -0.0005 | -0.0019 |
| xG weight 0.5 + luck fade 20, 0.1 | +0.0018 | +0.0014 | -0.0001 | +0.0007 | +0.0018 | +0.0011 | -0.0008 | -0.0007 | -0.0010 | -0.0018 | -0.0018 |
| xG weight 0.7 + luck fade 20, 0.1 | +0.0041 | +0.0034 | +0.0011 | +0.0028 | +0.0040 | +0.0037 | -0.0001 | +0.0008 | -0.0000 | -0.0022 | -0.0017 |

What the variants change (model.py, M2Params): `xg_weight` is the share of expected goals (vs actual goals) the ratings learn from; `k` how far one game moves a rating; `home` home ice; `g_weight` how much the starting goalie counts; `l_beta` how much a skater's on-ice impact counts; the luck fade takes back part of each team's recent goals minus expected goals.

Base settings: tuned by `backtest` on 2016-17 to 2020-21, with the overtime split refitted on every completed season (the same for every variant).

```json
{
  "xg_weight": 0.3,
  "k": 0.008,
  "k_early": 0.0,
  "early_games": 15,
  "carry": 1.0,
  "home": 0.09,
  "b2b": 0.05,
  "k_level": 0.0005,
  "tie_boost": 1.3,
  "ot_skill": 0.7937,
  "ot_home": -0.0342,
  "luck_games": 0,
  "luck_c": 0.0,
  "open_w": 0.0,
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
}
```
