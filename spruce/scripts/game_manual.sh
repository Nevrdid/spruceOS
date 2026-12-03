#!/bin/sh
# Open the current game's scraped PDF manual without terminating the emulator.
# Called by button_actions.sh after the shared helper functions are loaded.

# This script is executed as a separate process by button_actions.sh.
# Source Spruce helpers here; shell functions from the caller are not inherited.
. /mnt/SDCARD/spruce/scripts/helperFunctions.sh || exit 1

ROM_ROOT="/mnt/SDCARD/Roms"
LAST_GAME="/mnt/SDCARD/spruce/flags/lastgame.lock"
READER32="/mnt/SDCARD/spruce/bin/mugreen2"
READER64="/mnt/SDCARD/spruce/bin64/mugreen2"

fail() {
    log_message "game_manual.sh: $1"
    return 1
}

# autoresume consumes lastgame.lock at boot. During normal play the supervisor's
# emulator_launched flag is the authoritative indication that a game is active.
if ! flag_check "emulator_launched"; then
    fail "No active emulator session; refusing to open a manual."
    exit 1
fi

if [ ! -s "$LAST_GAME" ]; then
    fail "lastgame.lock is missing or empty."
    exit 1
fi

launch_command="$(cat "$LAST_GAME")"
case "$launch_command" in
    *"/mnt/SDCARD/Emu/"*|*"/media/SDCARD0/Emu/"*) ;;
    *)
        fail "lastgame.lock does not describe an emulator launch."
        exit 1
        ;;
esac

# PyUI stages the ROM as the final quoted argument to its emulator launch script.
rom_path="$(printf '%s\n' "$launch_command" | sed -n 's/.*"\(.*\)"[[:space:]]*$/\1/p')"
[ -n "$rom_path" ] || {
    fail "Could not extract the ROM path from lastgame.lock."
    exit 1
}

rom_path="$(readlink -f "$rom_path" 2>/dev/null)"
case "$rom_path" in
    "$ROM_ROOT"/*) ;;
    *)
        fail "The staged ROM is outside the scraped ROM directory: $rom_path"
        exit 1
        ;;
esac

relative_rom="${rom_path#"$ROM_ROOT"/}"
system_folder="${relative_rom%%/*}"
[ -n "$system_folder" ] && [ "$system_folder" != "$relative_rom" ] || {
    fail "Could not determine the ROM system folder."
    exit 1
}

rom_filename="${rom_path##*/}"
rom_stem="${rom_filename%.*}"
manual="$ROM_ROOT/$system_folder/Manuals/$rom_stem.pdf"

if [ ! -f "$manual" ]; then
    fail "No manual found at $manual"
    exit 1
fi
if [ "$(head -c 5 "$manual" 2>/dev/null)" != "%PDF-" ]; then
    fail "The manual is not a valid PDF: $manual"
    exit 1
fi

case "$(uname -m)" in
    aarch64|arm64) reader="$READER64" ;;
    *) reader="$READER32" ;;
esac
if [ ! -x "$reader" ]; then
    fail "MuGreen2 is missing or not executable: $reader"
    exit 1
fi

# EMU_PROCESSES is populated by helperFunctions.sh from the shared shutdown
# list. Add the standalone emulators handled by button_actions.sh as well.
GAME_PROCESSES="$EMU_PROCESSES scummvm scummvm.64 scummvm.a30 scummvm.mini gvu bigpemu vtree.a30 vtree.mini vtree.aarch64 grout32 grout64"

paused_processes=""
resume_game() {
    [ -n "$paused_processes" ] || return 0
    log_message "game_manual.sh: Resuming emulator process(es):$paused_processes"
    for process in $paused_processes; do
        killall -q -CONT "$process" 2>/dev/null
    done
    paused_processes=""
}

# Install cleanup before sending SIGSTOP so every normal exit path resumes
# anything this script successfully paused.
trap 'resume_game' 0
trap 'exit 1' HUP INT TERM

for process in $GAME_PROCESSES; do
    if killall -q -0 "$process" 2>/dev/null; then
        if killall -q -STOP "$process" 2>/dev/null; then
            paused_processes="$paused_processes $process"
        fi
    fi
done

if [ -z "$paused_processes" ]; then
    fail "No supported emulator process was found; refusing to launch MuGreen2."
    exit 1
fi

log_message "game_manual.sh: Opening $manual"
"$reader" "$manual" &
reader_pid=$!
wait "$reader_pid"
reader_status=$?

resume_game
trap - 0 HUP INT TERM
exit "$reader_status"
