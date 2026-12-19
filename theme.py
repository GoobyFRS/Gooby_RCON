"""Colors, fonts and the shared button style for the Gooby_RCON windows."""

import sys
import tkinter as tk
from typing import Callable

MC_BG        = "#1a1a1a"       # deep dark background
MC_CONSOLE   = "#0d0d0d"       # console pane
MC_TEXT      = "#e0e0e0"       # main text
MC_GREEN     = "#55ff55"       # Minecraft lime
MC_YELLOW    = "#ffff55"       # Minecraft yellow
MC_RED       = "#ff5555"       # Minecraft red
MC_AQUA      = "#55ffff"       # Minecraft aqua
MC_GRAY      = "#aaaaaa"       # Minecraft gray
MC_GOLD      = "#ffaa00"       # status / accent
MC_PANEL     = "#252525"       # panel bg
MC_BORDER    = "#3a3a3a"       # border
MC_INPUT_BG  = "#111111"       # command input bg
FONT_CONSOLE = ("Courier New", 10)
FONT_UI      = ("Segoe UI", 10) if sys.platform == "win32" else ("DejaVu Sans", 10)
FONT_BOLD    = ("Segoe UI", 10, "bold") if sys.platform == "win32" else ("DejaVu Sans", 10, "bold")

_BUTTON_DEFAULTS: dict[str, object] = {
    "bg": MC_BORDER,
    "fg": MC_TEXT,
    "activebackground": "#555",
    "font": FONT_UI,
    "relief": "flat",
    "padx": 18,
    "pady": 4,
    "cursor": "hand2",
}


def make_button(
    parent: tk.Misc,
    text: str,
    command: Callable[[], object],
    **overrides: object,
) -> tk.Button:
    """Create a flat button with the app's shared styling.

    The defaults give the gray secondary button used by Close and Cancel.
    Pass only the options that differ.

    Args:
        parent: The widget that will contain the button.
        text: The button label.
        command: Called when the button is pressed.
        **overrides: Tk button options that replace the defaults.

    Returns:
        The new button. The caller places it with pack or grid.
    """
    options = {**_BUTTON_DEFAULTS, **overrides}
    return tk.Button(parent, text=text, command=command, **options)
