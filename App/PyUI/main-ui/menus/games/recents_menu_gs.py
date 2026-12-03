
from typing import List
import os
import struct

from controller.controller import Controller
from controller.controller_inputs import ControllerInput
from display.display import Display
from menus.common.bottom_bar import BottomBarHint
from devices.device import Device
from display.resize_type import ResizeType
from menus.games.recents_menu import RecentsMenu
from menus.games.utils.custom_gameswitcher_list_manager import CustomGameSwitcherListManager
from menus.games.utils.recents_manager import RecentsManager
from menus.games.utils.rom_info import RomInfo
from themes.theme import Theme
from utils.consts import GAME_SWITCHER
from utils.py_ui_config import PyUiConfig
from utils.logger import PyUiLogger


# PyUI's own pointer size selects the matching MuGreen2 build.
MUGREEN2_BIN_DIR = "/mnt/SDCARD/spruce/bin64" if struct.calcsize("P") == 8 else "/mnt/SDCARD/spruce/bin"
MUGREEN2_EXECUTABLE = os.path.join(MUGREEN2_BIN_DIR, "mugreen2")


class RecentsMenuGS(RecentsMenu):
    def __init__(self):
        super().__init__()

    
    def run_rom_selection(self) :
        return self._run_rom_selection("Game Switcher")
    
    def _get_bottom_bar_hints(self, selected_entry):
        hints = super()._get_bottom_bar_hints(selected_entry)
        hints.append(BottomBarHint(ControllerInput.Y, "Open PDF"))
        return hints

    def get_additional_selection_inputs(self):
        return [ControllerInput.Y]

    @staticmethod
    def _get_manual_pdf_path(rom_info):
        if rom_info is None or not getattr(rom_info, "rom_file_path", None):
            return None

        rom_path = os.path.abspath(rom_info.rom_file_path)
        rom_name = os.path.splitext(os.path.basename(rom_path))[0] + ".pdf"
        system = getattr(rom_info, "game_system", None)
        system_roots = getattr(system, "folder_paths", ()) if system is not None else ()

        # Manuals is beside the system's ROM folder, even when the ROM is nested.
        matching_roots = []
        for root in system_roots:
            root = os.path.abspath(root)
            try:
                if os.path.commonpath((rom_path, root)) == root:
                    matching_roots.append(root)
            except ValueError:
                continue

        if not matching_roots:
            return None

        system_root = max(matching_roots, key=len)
        pdf_path = os.path.join(system_root, "Manuals", rom_name)
        return pdf_path if os.path.isfile(pdf_path) else None

    def handle_additional_selection_input(self, controller_input, selected_entry=None):
        if controller_input != ControllerInput.Y:
            return False

        pdf_path = self._get_manual_pdf_path(selected_entry)
        if pdf_path is None:
            PyUiLogger.get_logger().warning("No matching PDF manual found for the selected Game Switcher entry")
            return True

        if not os.path.isfile(MUGREEN2_EXECUTABLE):
            PyUiLogger.get_logger().error(f"MuGreen2 executable not found: {MUGREEN2_EXECUTABLE}")
            return True

        # Run synchronously so PyUI resumes in the Game Switcher when MuGreen2 exits.
        Display.deinit_display()
        try:
            Device.get_device().run_cmd([MUGREEN2_EXECUTABLE, pdf_path])
        finally:
            Controller.clear_input_queue()
            Display.reinitialize()
        return True

    def get_amount_of_recents_to_allow(self):
        return Device.get_device().get_system_config().game_switcher_game_count()

    def default_to_last_game_selection(self):
        return False
   
    def prefer_savestate_screenshot(self):
        return Device.get_device().get_system_config().use_savestate_screenshots(GAME_SWITCHER)

    def get_rom_list(self) -> List[RomInfo]:
        if(PyUiConfig.get_gameswitcher_path() is not None and Device.get_device().get_system_config().use_custom_gameswitcher_path()):
            return CustomGameSwitcherListManager.get_recents()
        else:
            return RecentsManager.get_recents()
        
    def get_view_type(self):
        return Theme.get_view_type_for_game_switcher()

    def get_game_select_use_vertical_carousel(self):
        return Theme.get_game_switcher_use_vertical_carousel()

    def full_screen_grid_resize_type(self):
        return Theme.get_resize_type_for_game_switcher()

    def get_set_top_bar_text_to_game_selection(self):
        return Theme.get_set_top_bar_text_to_game_selection_for_game_switcher()

    def get_image_resize_height_multiplier(self):
        if(ResizeType.ZOOM == Theme.get_resize_type_for_game_switcher() and Theme.true_full_screen_game_switcher()):
            return 1.0
        else:
            return None  
