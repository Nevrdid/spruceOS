"""ScreenScraper API helpers for box art and manual lookup.

ROM hashes are used first for precise identification. If a ROM cannot be hashed or the
hash lookup cannot identify a game, the API's title-search endpoint is used instead.
spruce's developer credentials come from ss.bin, which the release workflows write from GitHub
secrets; the user's login is kept in plain text, as Skyscraper and Scrappy keep it.
"""

import base64
import json
import os
import ssl
import threading
import time
import zipfile
import zlib
from contextlib import contextmanager
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from utils.boxart import ss_regions
from utils.boxart.name_matcher import GameNameMatcher
from utils.logger import PyUiLogger

API = "https://api.screenscraper.fr/api2/"
SOFTNAME = "spruceOS"
DEV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ss.bin")
# Not protection (the key ships beside it): only keeps the developer login out of plain-text
# searches of release archives. The workflows encode it the same way.
DEV_KEY = b"spruceOS box art"
USER_FILE = "/mnt/SDCARD/Saves/spruce/screenscraper.json"
HASH_LIMIT = 64 * 1024 * 1024
TIMEOUT = 20
BUSY_RETRIES = 5
FAILURES_IN_A_ROW = 3

# Why a run stops using ScreenScraper; the rest of the run uses libretro
LOGIN = "login"        # user name/password (or our developer account) rejected
QUOTA = "quota"        # today's request allowance is used up
CLOSED = "closed"      # API closed, for everyone or for this kind of account
NETWORK = "network"    # no connection to ScreenScraper
CLOCK = "clock"        # TLS certificate rejected: almost always a wrong system clock


class ScreenScraperError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


def _load(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def encode_dev(credentials: dict) -> bytes:
    """ss.bin's contents for the developer login; _load_dev reads it back."""
    raw = json.dumps(credentials).encode()
    return base64.b64encode(bytes(b ^ DEV_KEY[i % len(DEV_KEY)] for i, b in enumerate(raw)))


def _load_dev(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            raw = base64.b64decode(f.read())
        data = json.loads(bytes(b ^ DEV_KEY[i % len(DEV_KEY)] for i, b in enumerate(raw)))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def rom_hash(path: str):
    """(CRC32 as 8 hex digits, size, file name) for a ROM, or None when it cannot be hashed."""
    try:
        if path.lower().endswith(".zip") and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                files = [i for i in z.infolist() if not i.is_dir()]
            if len(files) == 1:
                member = files[0]
                return f"{member.CRC:08X}", member.file_size, os.path.basename(member.filename)
        size = os.path.getsize(path)
        if size > HASH_LIMIT:
            return None
        crc = 0
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                crc = zlib.crc32(chunk, crc)
        return f"{crc & 0xFFFFFFFF:08X}", size, os.path.basename(path)
    except (OSError, zipfile.BadZipFile):
        return None


class ScreenScraper:
    def __init__(self):
        dev = _load_dev(DEV_FILE)
        user = _load(USER_FILE)
        self.devid = str(dev.get("devid", ""))
        self.devpassword = str(dev.get("devpassword", ""))
        self.username = str(user.get("username", ""))
        self.password = str(user.get("password", ""))
        self.stopped = None  # set to a reason when this run gave up on ScreenScraper
        self.threads = 1
        self._slots = threading.BoundedSemaphore(1)
        self._stop_lock = threading.Lock()
        self._failures = 0

    def has_dev_credentials(self) -> bool:
        return bool(self.devid and self.devpassword)

    def signed_in(self) -> bool:
        return bool(self.username and self.password)

    def ready(self) -> bool:
        return self.has_dev_credentials() and self.signed_in() and self.stopped is None

    @staticmethod
    def save_login(username: str, password: str):
        os.makedirs(os.path.dirname(USER_FILE), exist_ok=True)
        tmp = USER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"username": username, "password": password}, f)
        os.replace(tmp, USER_FILE)

    @staticmethod
    def sign_out():
        try:
            os.remove(USER_FILE)
        except FileNotFoundError:
            pass

    def stop(self, kind: str):
        with self._stop_lock:
            if self.stopped is None:
                self.stopped = kind
                PyUiLogger.get_logger().warning(f"ScreenScraper: stopped for this run ({kind})")

    def _params(self, **extra) -> str:
        params = {
            "devid": self.devid,
            "devpassword": self.devpassword,
            "softname": SOFTNAME,
            "output": "json",
        }
        params.update({"ssid": self.username, "sspassword": self.password})
        params.update(extra)
        return urlencode(params)

    def _get(self, endpoint: str, per_game: bool = False, **params) -> Optional[dict]:
        """The decoded answer, or None when ScreenScraper does not know the game.

        per_game: a timeout or unreadable reply gives None for this game; only several in a row
        stop the run.
        """
        url = API + endpoint + "?" + self._params(**params)
        for attempt in range(BUSY_RETRIES + 1):
            try:
                with urlopen(url, timeout=TIMEOUT) as response:
                    body = response.read()
                data = json.loads(body.decode("utf-8", errors="replace"))
                with self._stop_lock:
                    self._failures = 0
                return data
            except HTTPError as e:
                if e.code == 404:
                    return None
                if e.code == 429:
                    # every thread the account allows is busy: wait, then give this game up
                    if attempt < BUSY_RETRIES:
                        time.sleep(2 + attempt)
                        continue
                    return None
                if e.code == 403:
                    raise ScreenScraperError(LOGIN, f"HTTP {e.code}")
                if e.code in (430, 431):
                    raise ScreenScraperError(QUOTA, f"HTTP {e.code}")
                if e.code in (401, 423, 426):
                    raise ScreenScraperError(CLOSED, f"HTTP {e.code}")
                PyUiLogger.get_logger().info(f"ScreenScraper: {endpoint} HTTP {e.code}")
                return None
            except URLError as e:
                if isinstance(e.reason, ssl.SSLCertVerificationError):
                    raise ScreenScraperError(CLOCK, str(e.reason))
                raise ScreenScraperError(NETWORK, str(e.reason))
            except (OSError, ValueError) as e:
                if not per_game:
                    raise ScreenScraperError(NETWORK, str(e))
                with self._stop_lock:
                    self._failures += 1
                    failures = self._failures
                if failures >= FAILURES_IN_A_ROW:
                    raise ScreenScraperError(NETWORK, str(e))
                PyUiLogger.get_logger().info(f"ScreenScraper: {endpoint} failed ({e}), no result for this game")
                return None
        return None

    def account(self) -> dict:
        """ScreenScraper's ssuser record for the signed-in user; raises ScreenScraperError."""
        data = self._get("ssuserInfos.php")
        user = (data or {}).get("response", {}).get("ssuser")
        if not isinstance(user, dict):
            raise ScreenScraperError(LOGIN, "no user record")
        return user

    def start(self) -> dict:
        """Require both ScreenScraper logins and use the user's allowed thread count."""
        if not self.has_dev_credentials() or not self.signed_in():
            raise ScreenScraperError(LOGIN, "developer and user credentials are required")
        user = self.account()
        try:
            self.threads = max(1, int(user.get("maxthreads", 1)))
        except (TypeError, ValueError):
            self.threads = 1
        self._slots = threading.BoundedSemaphore(self.threads)
        return user

    @contextmanager
    def slot(self):
        with self._slots:
            yield

    @staticmethod
    def _game_has_media(game: dict, media_types) -> bool:
        media = game.get("medias", [])
        return isinstance(media, list) and any(
            isinstance(item, dict) and item.get("type") in media_types and item.get("url")
            for item in media
        )

    def _game_by_name(self, system_id: int, rom_name: str, media_types, preferred_region=None, cancelled=None) -> Optional[dict]:
        """Search ScreenScraper by normalized ROM title when hash identification fails."""
        matcher = GameNameMatcher(preferred_region)
        search_name = matcher.normalize_name(rom_name)
        if not search_name or (cancelled is not None and cancelled()):
            return None

        data = self._get(
            "jeuRecherche.php", per_game=True, systemeid=system_id, recherche=search_name
        )
        response = (data or {}).get("response", {})
        games = response.get("jeux", []) if isinstance(response, dict) else []
        if isinstance(games, dict):
            games = games.get("jeu", games)
        if isinstance(games, dict):
            games = [games]
        if not isinstance(games, list):
            return None

        # Restrict to the requested system and games that actually contain the
        # requested media, then rank titles with the same matcher as Libretro boxart.
        candidates = []
        for game in games:
            if not isinstance(game, dict):
                continue
            system = game.get("systeme")
            result_system_id = system.get("id") if isinstance(system, dict) else None
            if result_system_id is not None and str(result_system_id) != str(system_id):
                continue
            if self._game_has_media(game, media_types):
                candidates.append(game)
        if not candidates:
            return None

        def title(game):
            name = game.get("nom")
            if isinstance(name, str):
                return name
            if isinstance(name, dict):
                return name.get("text") or name.get("nom") or ""
            names = game.get("noms")
            if isinstance(names, list):
                for entry in names:
                    if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                        return entry["text"]
            return ""

        return matcher.find_best_named_item(search_name, candidates, title)

    def _lookup_game(self, system_id: int, rom_path: str, rom_name: str,
                     media_types, preferred_region=None, cancelled=None) -> Optional[dict]:
        """Try ROM identification first, then ScreenScraper's title-search endpoint."""
        if cancelled is not None and cancelled():
            return None

        found = rom_hash(rom_path)
        game = None
        if found:
            crc, size, file_name = found
            PyUiLogger.get_logger().info(
                f"ScreenScraper: hash lookup systemeid={system_id}, romnom={file_name!r}, "
                f"romtaille={size}, crc={crc}"
            )
            with self.slot():
                if self.stopped is not None or (cancelled is not None and cancelled()):
                    return None
                data = self._get(
                    "jeuInfos.php", per_game=True, romtype="rom", systemeid=system_id,
                    romnom=file_name, romtaille=size, crc=crc
                )
            candidate = (data or {}).get("response", {}).get("jeu")
            if isinstance(candidate, dict):
                # A hash-identified game is the most reliable match. Do not spend
                # another API request searching its title just because it lacks media.
                return candidate
        else:
            PyUiLogger.get_logger().info(
                f"ScreenScraper: ROM hash unavailable; using title search for {rom_name!r}"
            )

        if cancelled is not None and cancelled():
            return game
        with self.slot():
            if self.stopped is not None or (cancelled is not None and cancelled()):
                return game
            searched = self._game_by_name(system_id, rom_name, media_types, preferred_region, cancelled)
        if searched is not None:
            PyUiLogger.get_logger().info(
                f"ScreenScraper: title search matched game {searched.get('id', '?')} "
                f"{searched.get('nom', searched.get('noms', ''))!r} for {rom_name!r}"
            )
            return searched
        return game

    def box_art_url(self, system_id: int, rom_path: str, rom_name: str, spruce_region,
                    max_width: int, max_height: int, cancelled=None) -> Optional[str]:
        """URL of the front box for a ROM, or None. Raises ScreenScraperError to stop the run.

        cancelled: checked once a thread is free, so a stopped run skips lookups still queued.
        """
        game = self._lookup_game(
            system_id, rom_path, rom_name, ("box-2D",), preferred_region=spruce_region, cancelled=cancelled
        )
        if not isinstance(game, dict):
            return None
        media = game.get("medias", [])
        if not isinstance(media, list):
            return None
        boxes = [m for m in media if isinstance(m, dict)
                 and m.get("type") == "box-2D" and m.get("url")]
        if not boxes:
            return None
        order = ss_regions.priorities(rom_name, spruce_region)
        rank = {key: i for i, key in enumerate(order)}
        boxes.sort(key=lambda m: rank.get(m.get("region", ""), len(rank)))
        return boxes[0]["url"] + "&" + urlencode(
            {"maxwidth": max_width, "maxheight": max_height, "outputformat": "png"})

    def manual_url(self, system_id: int, rom_path: str, rom_name: str, spruce_region,
                   cancelled=None) -> Optional[str]:
        """URL of the manual PDF for a ROM, using title search if hash lookup fails."""
        logger = PyUiLogger.get_logger()
        logger.info(
            f"ScreenScraper manuals: lookup systemeid={system_id}, "
            f"preferred_region={spruce_region!r}, rom_name={rom_name!r}"
        )
        game = self._lookup_game(
            system_id, rom_path, rom_name, ("manuel", "manual"), preferred_region=spruce_region, cancelled=cancelled
        )
        if not isinstance(game, dict):
            logger.info(f"ScreenScraper manuals: no game record for {rom_path}")
            return None

        media = game.get("medias", [])
        if not isinstance(media, list):
            logger.warning(
                f"ScreenScraper manuals: unexpected medias value for {rom_path}: "
                f"{type(media).__name__}"
            )
            media = []
        logger.info(
            f"ScreenScraper manuals: matched game {game.get('id', '?')} "
            f"{game.get('nom', game.get('noms', ''))!r}; "
            f"media_count={len(media)}; media_types_regions="
            f"{[(m.get('type'), m.get('region'), bool(m.get('url'))) for m in media if isinstance(m, dict)]}"
        )
        manuals = [m for m in media if isinstance(m, dict)
                   and m.get("type") in ("manuel", "manual") and m.get("url")]
        if not manuals:
            logger.info(
                f"ScreenScraper manuals: no recognized manual media for {rom_path}; "
                f"accepted_types=('manuel', 'manual')"
            )
            return None
        order = ss_regions.priorities(rom_name, spruce_region)
        rank = {key: i for i, key in enumerate(order)}
        manuals.sort(key=lambda m: rank.get(m.get("region", ""), len(rank)))
        selected = manuals[0]
        logger.info(
            f"ScreenScraper manuals: {len(manuals)} candidate(s); selected region="
            f"{selected.get('region')!r}, rank={rank.get(selected.get('region', ''), len(rank))}; "
            f"region_priority={order}"
        )
        return selected["url"]
