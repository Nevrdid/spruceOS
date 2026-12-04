"""Download missing ROM manuals from ScreenScraper into each system's Manuals folder."""

import os
from urllib.request import urlopen

from devices.device import Device
from display.display import Display
from menus.language.language import Language
from utils.boxart.screenscraper import CLOCK, CLOSED, LOGIN, NETWORK, QUOTA, ScreenScraper, ScreenScraperError
from utils.boxart.ss_systems import SYSTEM_IDS
from utils.logger import PyUiLogger
from utils.user_prompt import UserPrompt


class ManualScraper:
    """Scrape ScreenScraper manuals, storing one PDF per ROM in the system-level Manuals folder."""

    def __init__(self):
        device = Device.get_device()
        self.roms_dir = device.get_roms_dir()
        self.system_utils = device.get_game_system_utils()
        self.preferred_region = device.get_system_config().get_preferred_region()
        self.client = ScreenScraper()
        self.cancelled = False
        self._folder_to_system = {}
        for system in self.system_utils.get_active_systems():
            for path in system.folder_paths:
                self._folder_to_system[os.path.basename(path)] = system.system_name

    def _message(self, message):
        PyUiLogger.get_logger().info(message)
        Display.display_message(message)

    def _check_wifi(self):
        if not Device.get_device().is_wifi_enabled():
            Display.display_message(Language.label("wifiMustBeConnected", "Wifi must be connected"), 2000)
            return False
        return True

    @staticmethod
    def _is_pdf(path):
        try:
            with open(path, "rb") as f:
                return f.read(5) == b"%PDF-"
        except OSError:
            return False

    def _download_one(self, task):
        system_id, rom_path, rom_name, target = task
        if self.cancelled:
            return False
        try:
            url = self.client.manual_url(
                system_id, rom_path, rom_name, self.preferred_region,
                cancelled=lambda: self.cancelled
            )
            if not url or self.cancelled:
                return False
            os.makedirs(os.path.dirname(target), exist_ok=True)
            tmp = target + ".part"
            try:
                with urlopen(url, timeout=30) as response, open(tmp, "wb") as output:
                    while True:
                        if self.cancelled:
                            return False
                        chunk = response.read(16384)
                        if not chunk:
                            break
                        output.write(chunk)
                if self.cancelled or not self._is_pdf(tmp):
                    PyUiLogger.get_logger().warning(f"ManualScraper: invalid or incomplete PDF for {rom_path}")
                    return False
                os.replace(tmp, target)
                return True
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
        except ScreenScraperError as error:
            self.client.stop(error.kind)
            return False
        except Exception as error:
            PyUiLogger.get_logger().warning(f"ManualScraper: failed {rom_path}: {error}")
            return False

    def get_manual_path_for_rom(self, game_system, rom_path, rom_name):
        """Return the system-level manual path in the ROM root containing this game."""
        rom_realpath = os.path.realpath(rom_path)
        matching_roots = []
        for system_path in getattr(game_system, "folder_paths", []):
            root = os.path.realpath(system_path)
            try:
                if os.path.commonpath((root, rom_realpath)) == root:
                    matching_roots.append(root)
            except ValueError:
                continue
        if not matching_roots:
            return None

        # A system can have multiple configured ROM roots; use the one containing this ROM.
        system_root = max(matching_roots, key=len)
        return os.path.join(system_root, "Manuals", rom_name + ".pdf")

    def has_manual_for_rom(self, game_system, rom_path, rom_name):
        path = self.get_manual_path_for_rom(game_system, rom_path, rom_name)
        return bool(path and os.path.isfile(path))

    def delete_manual_for_rom(self, game_system, rom_path, rom_name):
        path = self.get_manual_path_for_rom(game_system, rom_path, rom_name)
        if not path or not os.path.isfile(path):
            self._message(Language.label("manualScraperNoManualToDelete", "No manual exists for this game."))
            return False
        try:
            os.remove(path)
        except OSError as error:
            PyUiLogger.get_logger().warning(f"ManualScraper: could not delete {path}: {error}")
            self._message(Language.label("manualScraperDeleteFailed", "Could not delete the manual."))
            return False
        self._message(Language.label("manualScraperDeleted", "Manual deleted."))
        return True

    def download_manual_for_rom(self, game_system, rom_path, rom_name):
        """Download the selected ROM's manual into its system-level Manuals folder."""
        if not self._check_wifi():
            self._message(Language.label(
                "manualScraperOffline", "Could not reach ScreenScraper. Check Wi-Fi and try again."
            ))
            return
        if not self.client.has_dev_credentials() or not self.client.signed_in():
            self._message(Language.label(
                "screenscraperSignInRequired", "Sign in to ScreenScraper before downloading manuals."
            ))
            return

        system_id = SYSTEM_IDS.get(game_system.system_name.upper())
        if system_id is None:
            self._message(Language.label("manualScraperUnsupportedSystem", "This system is not supported by ScreenScraper."))
            return

        target = self.get_manual_path_for_rom(game_system, rom_path, rom_name)
        if target is None:
            self._message(Language.label("manualScraperUnsupportedSystem", "Could not locate this system's ROM folder."))
            return
        if os.path.isfile(target):
            self._message(Language.label("manualScraperAlreadyExists", "A manual already exists for this game."))
            return

        try:
            self.client.start()
        except ScreenScraperError as error:
            self.client.stop(error.kind)
            messages = {
                LOGIN: "ScreenScraper rejected the login.",
                QUOTA: "Today's ScreenScraper request limit has been reached.",
                CLOSED: "ScreenScraper is currently unavailable for this account.",
                NETWORK: "Could not connect to ScreenScraper.",
                CLOCK: "ScreenScraper's certificate was rejected; check the device date and time."
            }
            self._message(Language.label(
                "manualScraperStartFailed", messages.get(error.kind, messages[NETWORK])
            ))
            return

        self.cancelled = False
        if self._download_one((system_id, rom_path, rom_name, target)):
            self._message(Language.label("manualScraperOneComplete", "Manual downloaded successfully."))
        elif self.client.stopped:
            self._message(Language.label("manualScraperStoppedByService", "ScreenScraper is unavailable."))
        else:
            self._message(Language.label("manualScraperOneMissing", "No manual was found for this game."))
