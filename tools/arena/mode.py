"""Arena mode detection from the local League APIs (read-only, passive).

Arena is every queue whose game mode is CHERRY: the classic Arena (1700/1710), the
"Arena da Bravura" (1740, random champions) and other variants (1750, 1704...). The sources do
not say which variant their data comes from, so the panel says so instead of guessing.
Standard library only; the app shell imports this module.
"""
ARENA_GAME_MODE = 'CHERRY'


def field(value, name):
    """value[name] when value is a dict; anything malformed reads as missing."""
    return value.get(name) if isinstance(value, dict) else None


def queue_game_mode(gameflow_session):
    """gameMode of the LCU /lol-gameflow/v1/session queue (or None)."""
    return field(field(field(gameflow_session, 'gameData'), 'queue'), 'gameMode')


def is_arena_gameflow(gameflow_session):
    return queue_game_mode(gameflow_session) == ARENA_GAME_MODE


def is_arena_live(payload):
    """The live client API (127.0.0.1:2999 allgamedata) reports gameMode CHERRY."""
    return field(field(payload, 'gameData'), 'gameMode') == ARENA_GAME_MODE
