#!/usr/bin/env python3
import argparse
import logging
import sys
import signal
import gi
import json
import html
gi.require_version('Playerctl', '2.0')
from gi.repository import Playerctl, GLib

logger = logging.getLogger(__name__)

# Ensure stdout uses UTF-8 so non-ASCII characters (e.g., Japanese) are printed correctly
try:
    sys.stdout.reconfigure(encoding='utf-8')  # Python 3.7+
except Exception:
    pass

# --- Scrolling configuration/state ---
SCROLL_WIDTH = 50            # visible characters before scrolling
SCROLL_TICK_MS = 300         # update interval in milliseconds
SCROLL_SEPARATOR = '   '     # gap between loops

# Per-player scroll state: { alt: { 'raw': str, 'offset': int, 'player': Player } }
scroll_state = {}
last_active_alt = None


def _marquee_slice(raw_text: str, offset: int, width: int) -> str:
    """Return a wrap-around slice of length width from raw_text starting at offset."""
    loop_text = (raw_text or '') + SCROLL_SEPARATOR + (raw_text or '')
    n = len(loop_text)
    if n == 0:
        return ''
    offset = offset % n
    end = offset + width
    if end <= n:
        return loop_text[offset:end]
    # wrap
    return loop_text[offset:] + loop_text[:end - n]


def _tick():
    # Advance offset and redraw only for the active playing source
    try:
        # Choose active playing alt
        playing_alts = []
        for alt, state in list(scroll_state.items()):
            player = state.get('player')
            if not player:
                continue
            try:
                if getattr(player.props, 'status', None) == 'Playing':
                    playing_alts.append(alt)
            except Exception:
                pass

        active_alt = None
        if playing_alts:
            # Prefer the last active alt if it is still playing
            global last_active_alt
            if last_active_alt in playing_alts:
                active_alt = last_active_alt
            else:
                active_alt = playing_alts[0]

        if active_alt:
            state = scroll_state.get(active_alt)
            if state:
                raw = state.get('raw') or ''
                if len(raw) > SCROLL_WIDTH:
                    state['offset'] = state.get('offset', 0) + 1
                    write_output(raw, state.get('player'))
    except Exception as e:
        logger.debug(f"scroll tick error: {e}")
    return True  # keep the timer running


def write_output(text, player):
    logger.info('Writing output')

    # Use player's name as alt and replace literal 'None' in text with alt
    alt = player.props.player_name or ''

    # Ignore Firefox updates entirely (keep showing last non-Firefox output)
    if isinstance(alt, str) and alt.lower() == 'firefox':
        # also remove any existing scroll state for firefox to avoid tick usage
        scroll_state.pop(alt, None)
        return
    if text is None:
        text = ''
    else:
        try:
            # Replace any occurrence of the literal string 'None' with the alt
            text = text.replace('None', alt)
        except Exception:
            pass

    # Manage scroll state for this player
    raw_text = text if isinstance(text, str) else ''
    state = scroll_state.get(alt)
    if state is None or state.get('raw') != raw_text:
        # reset offset when text changes
        state = {'raw': raw_text, 'offset': 0, 'player': player}
        scroll_state[alt] = state
    else:
        # keep existing offset, just refresh player reference
        state['player'] = player

    # Update last active to the currently playing source
    try:
        if getattr(player.props, 'status', None) == 'Playing':
            global last_active_alt
            last_active_alt = alt
    except Exception:
        pass

    # Decide what to display: full text or a scrolling slice
    if len(raw_text) > SCROLL_WIDTH:
        display_text = _marquee_slice(raw_text, state.get('offset', 0), SCROLL_WIDTH)
    else:
        display_text = raw_text

    # Escape Pango/GTK markup special characters (e.g., &, <, >)
    display_text = html.escape(display_text, quote=False)

    output = {
        'text': display_text,
        'class': 'custom-' + alt,
        'alt': alt
    }

    sys.stdout.write(json.dumps(output, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def on_play(player, status, manager):
    logger.info('Received new playback status')
    on_metadata(player, player.props.metadata, manager)


def on_metadata(player, metadata, manager):
    logger.info('Received new metadata')
    track_info = ''

    if player.props.player_name == 'spotify' and \
            'mpris:trackid' in metadata.keys() and \
            ':ad:' in player.props.metadata['mpris:trackid']:
        track_info = 'AD PLAYING'
    elif player.get_artist() != '' and player.get_title() != '':
        track_info = '{artist} - {title}'.format(artist=player.get_artist(),
                                                 title=player.get_title())
    else:
        track_info = player.get_title()

    if player.props.status != 'Playing' and track_info:
        track_info = track_info
    write_output(track_info, player)


def on_player_appeared(manager, player, selected_player=None):
    if player is not None and (selected_player is None or player.name == selected_player):
        init_player(manager, player)
    else:
        logger.debug("New player appeared, but it's not the selected player, skipping")


def on_player_vanished(manager, player):
    logger.info('Player has vanished')
    try:
        alt = player.props.player_name or ''
        # Do not clear output if Firefox vanishes; just drop its state
        if isinstance(alt, str) and alt.lower() == 'firefox':
            scroll_state.pop(alt, None)
            return
        # For other players, drop state and clear line to let Waybar hide
        scroll_state.pop(alt, None)
        sys.stdout.write('\n')
        sys.stdout.flush()
    except Exception:
        pass


def init_player(manager, name):
    logger.debug('Initialize player: {player}'.format(player=name.name))
    player = Playerctl.Player.new_from_name(name)
    player.connect('playback-status', on_play, manager)
    player.connect('metadata', on_metadata, manager)
    manager.manage_player(player)
    on_metadata(player, player.props.metadata, manager)


def signal_handler(sig, frame):
    logger.debug('Received signal to stop, exiting')
    sys.stdout.write('\n')
    sys.stdout.flush()
    # loop.quit()
    sys.exit(0)


def parse_arguments():
    parser = argparse.ArgumentParser()

    # Increase verbosity with every occurrence of -v
    parser.add_argument('-v', '--verbose', action='count', default=0)

    # Define for which player we're listening
    parser.add_argument('--player')

    return parser.parse_args()


def main():
    arguments = parse_arguments()

    # Initialize logging
    logging.basicConfig(stream=sys.stderr, level=logging.DEBUG,
                        format='%(name)s %(levelname)s %(message)s')

    # Logging is set by default to WARN and higher.
    # With every occurrence of -v it's lowered by one
    logger.setLevel(max((3 - arguments.verbose) * 10, 0))

    # Log the sent command line arguments
    logger.debug('Arguments received {}'.format(vars(arguments)))

    manager = Playerctl.PlayerManager()
    loop = GLib.MainLoop()

    manager.connect('name-appeared', lambda *args: on_player_appeared(*args, arguments.player))
    manager.connect('player-vanished', on_player_vanished)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)

    for player in manager.props.player_names:
        if arguments.player is not None and arguments.player != player.name:
            logger.debug('{player} is not the filtered player, skipping it'
                         .format(player=player.name)
                         )
            continue

        init_player(manager, player)

    # Timer for marquee updates
    GLib.timeout_add(SCROLL_TICK_MS, _tick)

    loop.run()


if __name__ == '__main__':
    main()
