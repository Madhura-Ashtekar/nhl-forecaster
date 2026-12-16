"""Command line: python3 -I run.py <command>"""
import argparse
import logging
import sys
import unittest
from datetime import timedelta

from . import backfill, backtest, config, db, jobs, launchd, model, scheduler, stats, util, web

log = logging.getLogger("nhlf")


def _ago(ts: str | None) -> str:
    if not ts:
        return "never"
    s = int((util.utcnow() - util.parse_iso(ts)).total_seconds())
    if s < 120:
        return f"{s}s ago"
    if s < 7200:
        return f"{s // 60}m ago"
    if s < 172800:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def cmd_run(args) -> int:
    conn = db.connect()
    ctx = jobs.Context(conn)
    if args.job == "lineups":
        if args.all:
            name = "lineups_all"
            teams = [r[0] for r in conn.execute("SELECT abbrev FROM teams ORDER BY abbrev")]
        else:
            name = "lineups_manual"
            teams = args.teams or list(config.FEATURED_TEAMS)
        ok = scheduler.run_job(conn, name, jobs.snapshot_lineups, ctx, teams)
    else:
        name = {"archive": "archive_games", "season-schedule": "season_schedule"}.get(args.job, args.job)
        fn = {"teams": jobs.refresh_teams, "schedule": jobs.sync_schedule,
              "odds": jobs.snapshot_odds, "goalies": jobs.snapshot_goalies,
              "standings": jobs.snapshot_standings,
              "archive": jobs.archive_finished_games, "stats": jobs.refresh_stats,
              "predict": jobs.save_predictions, "season-schedule": jobs.sync_season_schedule,
              "season": jobs.run_season, "edge": jobs.snapshot_edge}[args.job]
        ok = scheduler.run_job(conn, name, fn, ctx)
    row = conn.execute("SELECT last_result, last_error FROM job_runs WHERE job = ?",
                       (name,)).fetchone()
    print(row["last_result"] if ok else f"FAILED: {row['last_error']}")
    return 0 if ok else 1


def cmd_status(_args) -> int:
    conn = db.connect()
    now = util.utcnow()
    size = sum(p.stat().st_size for p in config.DATA_DIR.glob("nhl.sqlite*")) / 1e6
    print(f"Database: data/nhl.sqlite ({size:.1f} MB)")
    print(f"Background schedule: {'installed' if launchd.is_installed() else 'not installed'}")
    print("Web app: " + (f"running at http://localhost:{launchd.WEB_PORT} and on home Wi-Fi"
                         if launchd.is_installed("web") else "not installed (run `install-web`)"))

    print("\nJobs:")
    for r in conn.execute("SELECT * FROM job_runs ORDER BY job"):
        err = ""
        if r["last_error_at"] and (not r["last_ok"] or r["last_error_at"] > r["last_ok"]):
            err = f"  LAST RUN FAILED: {r['last_error']}"
        print(f"  {r['job']:<15} ok {_ago(r['last_ok']):>9}  runs {r['runs']:>5}  "
              f"failures {r['failures']:>3}  {r['last_result'] or ''}{err}")

    day_ago = util.iso(now - timedelta(days=1))
    polls = [r["polled_at"] for r in conn.execute(
        "SELECT polled_at FROM odds_polls WHERE polled_at >= ? AND error IS NULL ORDER BY polled_at",
        (day_ago,))]
    gaps = sorted(((util.parse_iso(b) - util.parse_iso(a)).total_seconds(), a, b)
                  for a, b in zip(polls, polls[1:]))[-3:]
    print("\nLast 24 hours:")
    print(f"  odds polls: {len(polls)}, price changes: "
          f"{conn.execute('SELECT COUNT(*) FROM odds WHERE first_seen >= ?', (day_ago,)).fetchone()[0]}")
    if gaps:
        print("  longest gaps between odds polls: " +
              ", ".join(f"{g / 60:.0f} min after {a[11:16]}Z" for g, a, _ in reversed(gaps)))
    print(f"  goalie reports new/changed: "
          f"{conn.execute('SELECT COUNT(*) FROM goalie_reports WHERE first_seen >= ?', (day_ago,)).fetchone()[0]}")
    print(f"  lineup changes: "
          f"{conn.execute('SELECT COUNT(*) FROM lineup_snapshots WHERE first_seen >= ?', (day_ago,)).fetchone()[0]}"
          f" across {conn.execute('SELECT COUNT(DISTINCT team) FROM lineup_snapshots').fetchone()[0]} teams tracked")

    live_rows = conn.execute(
        """SELECT g.away, g.home, s.* FROM live_states s JOIN games g USING (game_id)
           WHERE s.id IN (SELECT MAX(id) FROM live_states GROUP BY game_id) AND s.polled_at >= ?
           ORDER BY g.start_utc""", (util.iso(now - timedelta(hours=6)),)).fetchall()
    if live_rows:
        print("\nLive games (last read):")
        for r in live_rows:
            lead, p = (r["home"], r["p_home"]) if r["p_home"] >= 0.5 else (r["away"], 1 - r["p_home"])
            when = "final" if r["game_state"] in ("OFF", "FINAL") else \
                f"period {r['period']}, {r['clock'] or ''} left"
            print(f"  {r['away']} {r['away_score']}–{r['home_score']} {r['home']} ({when}): "
                  f"{lead} {100 * p:.0f}%, read {_ago(r['polled_at'])}")

    print("\nFeatured teams:")
    today = util.et_date().isoformat()
    for team in config.FEATURED_TEAMS:
        s = conn.execute("SELECT * FROM standings_daily WHERE team = ? ORDER BY snapshot_date DESC "
                         "LIMIT 1", (team,)).fetchone()
        g = conn.execute("SELECT * FROM games WHERE (home = ? OR away = ?) AND game_date >= ? "
                         "AND state NOT IN ('FINAL', 'OFF') ORDER BY start_utc LIMIT 1",
                         (team, team, today)).fetchone()
        line = f"  {team}"
        if s:
            line += (f": {s['wins']}-{s['losses']}-{s['ot_losses']}, {s['points']} pts in "
                     f"{s['games_played']} GP, {s['division_rank']} in {s['division']}")
        print(line)
        if g:
            start = util.parse_iso(g["start_utc"]).astimezone()
            print(f"      next: {g['away']} @ {g['home']}, {start:%a %d %b %H:%M} (your time)")
            for side_team in (g["away"], g["home"]):
                gr = conn.execute("SELECT goalie, status FROM goalie_reports WHERE game_date = ? "
                                  "AND team = ? ORDER BY id DESC LIMIT 1",
                                  (g["game_date"], side_team)).fetchone()
                if gr:
                    print(f"      {side_team} goalie: {gr['goalie']} "
                          f"({gr['status'] or 'projected, no confirmation yet'})")
            ml = conn.execute("SELECT team, value FROM odds WHERE game_id = ? AND "
                              "market = 'MONEY_LINE_2_WAY' AND id IN (SELECT MAX(id) FROM odds "
                              "WHERE game_id = ? AND market = 'MONEY_LINE_2_WAY' GROUP BY side)",
                              (g["game_id"], g["game_id"])).fetchall()
            if ml:
                print("      moneyline: " + ", ".join(f"{r['team']} {r['value']:+.0f}" for r in ml))
        hurt = conn.execute(
            "SELECT p.player, p.injury_status, p.game_time_decision FROM lineup_players p "
            "WHERE p.snapshot_id = (SELECT MAX(id) FROM lineup_snapshots WHERE team = ?) AND "
            "(p.category = 'oi' OR p.injury_status IS NOT NULL OR p.game_time_decision = 1)",
            (team,)).fetchall()
        if hurt:
            def label(h):
                return h["injury_status"] or ("game-time decision" if h["game_time_decision"] else "out")
            print("      out/injured: " + ", ".join(f"{h['player']} ({label(h)})" for h in hurt))

    up = conn.execute(
        "SELECT COUNT(DISTINCT p.game_id) FROM predictions p JOIN games g USING (game_id) "
        "WHERE p.model = 'm2' AND g.start_utc > ?", (util.iso(now),)).fetchone()[0]
    waiting = conn.execute("SELECT COUNT(*) FROM game_stats WHERE source = 'nhl'").fetchone()[0]
    t = backtest.test_summary()
    print(f"\nModel: predictions saved for {up} upcoming games; "
          f"{waiting} finished games waiting for MoneyPuck's xG"
          + (f"; backtest picked {100 * t.get('m2', t['team_v1'])['accuracy']:.1f}% (BACKTEST.md)" if t else
             "; run `backtest` to tune it"))

    pbp = sum(1 for _ in (config.HISTORY_DIR / "nhl" / "pbp").rglob("*.json.gz")) \
        if (config.HISTORY_DIR / "nhl" / "pbp").exists() else 0
    mp_dir = config.HISTORY_DIR / "moneypuck"
    mp_files = [p for p in mp_dir.rglob("*") if p.is_file() and not p.name.endswith(".part")] \
        if mp_dir.exists() else []
    print(f"\nHistory: {pbp} NHL game feeds; {len(mp_files)} MoneyPuck files "
          f"({sum(p.stat().st_size for p in mp_files) / 1e6:.0f} MB)")
    return 0


def cmd_backtest(args) -> int:
    conn = db.connect()
    print(stats.refresh(conn, download=False))
    games = model.load_games(conn)
    if args.no_tune:
        team, elo, home_rate = backtest.load_params()
        m2 = backtest.load_m2_params(with_pick=False)  # the fixed protocol; the season pick is ROLLING.md's
    else:
        if args.keep_m1:
            team, elo, home_rate = backtest.load_params()
        else:
            team, elo, home_rate = backtest.tune(games)
        m2 = backtest.tune_m2(games, team)
    records = backtest.skater_records(games)
    # The overtime split is fitted on the tuning seasons' overtimes for the test (the saved
    # one was refitted on every completed season for daily use, test seasons included).
    rows = backtest.run(games, team, elo, home_rate, m2, records)
    team = backtest.with_ot(team, rows, "team_v1", backtest.TUNE_SEASONS)
    m2 = backtest.with_ot(m2, rows, "m2", backtest.TUNE_SEASONS)
    rows = backtest.run(games, team, elo, home_rate, m2, records)
    parts = backtest.ablation(games, m2, records)
    done = sorted({r["season"] for r in rows if r["season"] < config.CURRENT_SEASON})
    team_use = backtest.with_ot(team, rows, "team_v1", done)
    m2_use = backtest.with_ot(m2, rows, "m2", done)
    text = backtest.report(rows, team, elo, home_rate, backtest._in(rows, backtest.TUNE_SEASONS), m2, parts,
                           ot_use=(m2_use, len([r for r in backtest._in(rows, done) if r["went_ot"]])))
    (config.ROOT / "BACKTEST.md").write_text(text)
    test = backtest._in(rows, backtest.TEST_SEASONS)
    keys = ("m2", "team_v1", "elo", "home_only")
    summary = {k: backtest.score(test, k) for k in keys}
    summary["seasons"] = [min(backtest.TEST_SEASONS), max(backtest.TEST_SEASONS)]
    diff, se = backtest.paired(test, "team_v1", "m2")
    summary["m2_vs_m1"] = {"log_loss_change": diff, "se": se}
    backtest.save_params(team_use, elo, home_rate, summary, m2_use)
    for key in keys:
        s = summary[key]
        print(f"{key:10} test seasons: log loss {s['log_loss']:.4f}, brier {s['brier']:.4f}, "
              f"picked {100 * s['accuracy']:.1f}% of {s['n']} games")
    print(f"M2 minus M1: {diff:+.5f} log loss per game (± {se:.5f})")
    print(f"report: {config.ROOT / 'BACKTEST.md'}")
    return 0


def cmd_backtest_live(_args) -> int:
    from . import livebacktest
    out = livebacktest.run()
    print(f"live model: sigma {out['sigma']}, test log loss {out['test']:.4f}")
    print(f"report: {out['report']}")
    return 0


def cmd_backtest_season(_args) -> int:
    from . import seasonbacktest
    out = seasonbacktest.run()
    print(f"season odds, test seasons: playoff log loss {out['playoff_log_loss']:.4f}, "
          f"points error {out['points_rmse']:.1f}, inside the 10-90% range {100 * out['inside']:.0f}%")
    print(f"report: {seasonbacktest.REPORT}")
    return 0


def cmd_selftest(_args) -> int:
    tests = unittest.TestLoader().discover(str(config.ROOT / "tests"),
                                           top_level_dir=str(config.ROOT / "tests"))
    result = unittest.TextTestRunner(verbosity=1).run(tests)
    return 0 if result.wasSuccessful() else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="run.py", description="NHL Forecaster")
    p.add_argument("-v", "--verbose", action="store_true", help="also print the log to the terminal")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the database")
    sub.add_parser("tick", help="run whatever jobs are due (launchd calls this every minute)")
    sub.add_parser("loop", help="tick every minute in the foreground")
    r = sub.add_parser("run", help="run one job now")
    r.add_argument("job", choices=["teams", "schedule", "odds", "goalies", "lineups", "standings",
                                   "archive", "stats", "predict", "season-schedule", "season",
                                   "edge"])
    r.add_argument("--teams", nargs="+", help="lineups: NHL codes, e.g. SEA SJS")
    r.add_argument("--all", action="store_true", help="lineups: all 32 teams")
    sub.add_parser("status", help="what's been logged, and whether anything is failing")
    b = sub.add_parser("backfill", help="download past seasons")
    b.add_argument("what", choices=["nhl", "moneypuck", "all"])
    b.add_argument("--first", type=int, default=config.HISTORY_FIRST_SEASON)
    b.add_argument("--last", type=int, default=config.HISTORY_LAST_SEASON)
    w = sub.add_parser("serve", help="open the web app (http://localhost:8765)")
    w.add_argument("--port", type=int, default=8765)
    w.add_argument("--lan", action="store_true", help="also answer phones on the home network")
    t = sub.add_parser("backtest", help="tune the pre-game models and write BACKTEST.md")
    t.add_argument("--keep-m1", action="store_true",
                   help="keep the saved M1 and Elo settings; tune only M2")
    t.add_argument("--no-tune", action="store_true", help="use the saved settings")
    sub.add_parser("backtest-live", help="test the live win chance on past seasons and write LIVE_BACKTEST.md")
    sub.add_parser("backtest-trust", help="check the trust score's goalie part on past seasons and write "
                                          "TRUST_BACKTEST.md")
    sub.add_parser("backtest-season", help="test the season and playoff odds on past seasons and write "
                                           "SEASON_BACKTEST.md")
    bl = sub.add_parser("blind-test", help="predict recent games without their results, prove nothing "
                                           "leaked, then score them (BLIND_TEST.md)")
    bl.add_argument("--days", type=int, default=5, help="how many days back (default 5)")
    bl.add_argument("--last", default=None, help="last day, e.g. 2026-12-14 (default: the latest finished day)")
    sub.add_parser("backtest-rolling", help="test re-tuning every season on the seasons before it, pick "
                                            "this season's settings and write ROLLING.md")
    k = sub.add_parser("kalshi", help="download Kalshi's pre-game prices for finished games and compare the "
                                      "model with the market (MARKET.md)")
    k.add_argument("--no-download", action="store_true", help="only rewrite the report from what's saved")
    k.add_argument("--preseason", action="store_true",
                   help="work out every season's opening strengths again (normally once, on opening day)")
    h = sub.add_parser("season-history", help="replay this season's odds for past dates (for the charts)")
    h.add_argument("--first", default=None, help="first date, e.g. 2026-10-15 (default: 15 Oct)")
    h.add_argument("--last", default=None, help="last date (default: yesterday)")
    sub.add_parser("install-schedule", help="run `tick` every minute in the background (launchd)")
    sub.add_parser("uninstall-schedule", help="stop the background schedule")
    sub.add_parser("install-web", help="keep the web app running on the home network (launchd)")
    sub.add_parser("uninstall-web", help="stop the background web app")
    sub.add_parser("selftest", help="run the tests")
    args = p.parse_args(argv)

    util.setup_logging(args.verbose)
    if args.cmd == "init":
        db.connect().close()
        print(f"database ready: {config.DB_PATH}")
    elif args.cmd == "tick":
        log.info("tick: %s", scheduler.tick())
    elif args.cmd == "loop":
        scheduler.loop()
    elif args.cmd == "run":
        return cmd_run(args)
    elif args.cmd == "status":
        return cmd_status(args)
    elif args.cmd == "backfill":
        if args.what in ("moneypuck", "all"):
            backfill.backfill_moneypuck(args.first, args.last)
        if args.what in ("nhl", "all"):
            backfill.backfill_nhl(args.first, args.last)
    elif args.cmd == "serve":
        web.serve(args.port, args.lan)
    elif args.cmd == "backtest":
        return cmd_backtest(args)
    elif args.cmd == "backtest-live":
        return cmd_backtest_live(args)
    elif args.cmd == "backtest-trust":
        from . import trustbacktest
        out = trustbacktest.run()
        for x in out["levels"]:
            if x["n"]:
                print(f"{x['level']}: {x['n']} games, moved {100 * x['move']:.1f} pts, inside range "
                      f"{100 * x['inside']:.1f}%, calibration gap {100 * x['cal_puck']:.1f} (luck {100 * x['luck']:.1f})")
    elif args.cmd == "blind-test":
        from . import blindtest
        out = blindtest.run(db.connect(), args.days, args.last)
        print(f"{out['first']} to {out['last']}: {out['right']} of {out['n']} right (expected "
              f"{out['expected']:.1f}), log loss {out['ll']:.4f}; leak checks "
              f"{'passed' if out['leak_passed'] else 'FAILED'}. Details in BLIND_TEST.md")
        return 0 if out["leak_passed"] else 1
    elif args.cmd == "backtest-rolling":
        from . import rolling
        ev = rolling.run(db.connect())
        print(f"re-tuning every season, {min(ev['picks'])}-{max(ev['picks'])}: {ev['change']:+.5f} log loss "
              f"per game (± {ev['se']:.5f}) vs fixed settings over {ev['n']} games")
        print(f"in use this season: {ev['this_season']}")
        print(f"report: {config.ROOT / 'ROLLING.md'}")
        return 0
    elif args.cmd == "kalshi":
        conn = db.connect()
        if not args.no_download:
            from .sources import kalshi
            st = kalshi.save_prices(conn)
            print(f"kalshi: {st['matched']} games matched, {st['priced']} priced at puck drop "
                  f"({st['fetched']} downloaded, {st['cached']} from the cache)")
        if args.preseason or not args.no_download:
            from . import preseason
            print(preseason.update(conn, force=args.preseason))
        from . import marketcheck
        out = marketcheck.run(conn)
        print(out["summary"])
        print(f"report: {config.ROOT / 'MARKET.md'}")
        return 0
    elif args.cmd == "backtest-season":
        return cmd_backtest_season(args)
    elif args.cmd == "season-history":
        from . import season
        conn = db.connect()
        first = args.first or f"{config.CURRENT_SEASON // 10000}-10-15"
        last = args.last or (util.et_date() - timedelta(days=1)).isoformat()
        print(season.replay_history(conn, first, last))
    elif args.cmd == "install-schedule":
        print(launchd.install())
    elif args.cmd == "uninstall-schedule":
        print(launchd.uninstall())
    elif args.cmd == "install-web":
        print(launchd.install("web"))
        for a in ["localhost", *web.lan_addresses()]:
            print(f"  http://{a}:{launchd.WEB_PORT}")
    elif args.cmd == "uninstall-web":
        print(launchd.uninstall("web"))
    elif args.cmd == "selftest":
        return cmd_selftest(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
