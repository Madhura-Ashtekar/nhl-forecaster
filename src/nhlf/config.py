"""Settings and paths."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "nhl.sqlite"
RAW_DIR = DATA_DIR / "raw"            # compressed copies of fetched data, kept only when it changed
HISTORY_DIR = DATA_DIR / "history"    # past seasons: NHL game feeds, MoneyPuck files
LOG_DIR = ROOT / "logs"
LOCK_PATH = DATA_DIR / ".tick.lock"

# Sent with every request. Identifies the app honestly and carries no personal details.
USER_AGENT = "nhl-forecaster/0.1 (personal, non-commercial)"

CURRENT_SEASON = 20262027
FEATURED_TEAMS = ("SEA", "SJS")
ODDS_COUNTRY = "US"
EASTERN_TZ = "America/New_York"   # the NHL and Daily Faceoff date games in Eastern time

NHL_API = "https://api-web.nhle.com/v1"
DFO_SITE = "https://www.dailyfaceoff.com"
MONEYPUCK_DATA = "https://moneypuck.com/moneypuck/playerData"
MONEYPUCK_DOWNLOADS = "https://peter-tanner.com/moneypuck/downloads"

# Minimum seconds between two requests to the same site.
MIN_REQUEST_GAP = {
    "api-web.nhle.com": 0.5,
    "www.dailyfaceoff.com": 2.0,
    "moneypuck.com": 1.0,
    "peter-tanner.com": 1.0,
    "api.elections.kalshi.com": 0.5,   # Kalshi allows far more; this is plenty
}

# Keep the Mac from idle-sleeping while games are on (and 2 hours before the next one).
KEEP_AWAKE_DURING_GAMES = True

# Past seasons to download, by the year each season starts (2015 = 2015-16).
HISTORY_FIRST_SEASON = 2015
HISTORY_LAST_SEASON = 2025
