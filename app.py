#!/usr/bin/env python3

import tkinter as tk
from tkinter import scrolledtext, messagebox, simpledialog
import logging
import queue
import sys
import threading
import webbrowser
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from logging.handlers import RotatingFileHandler
from typing import Callable

from command_worker import CommandWorker
from paths import ICON_FILE, LEGACY_SETTINGS_FILE, LOG_FILE, SETTINGS_FILE, USER_FOLDER_MODE
from rcon import RCONAuthError, RCONClient, RCONConnectionError, RCONError
from settings import (
    DEFAULT_SESSION_NAME,
    MAX_SESSIONS,
    SessionProfile,
    SettingsError,
    load_sessions,
    migrate_legacy_settings,
    parse_port,
    save_sessions,
)

WIKI_LINK = str("https://github.com/GoobyFRS/Gooby_RCON/wiki")
ISSUES_LINK = str("https://github.com/GoobyFRS/Gooby_RCON/issues")

MAX_HISTORY_ENTRIES = 200
MAX_CONSOLE_LINES = 5000
MAX_UI_MESSAGES = 1000
MAX_MESSAGES_PER_TICK = 100
SAVE_PASSWORD_LABEL = "Save password (stored unencrypted on this computer)"


def setup_logging() -> logging.Logger:
    """Create a rotating file logger for the app.

    The log folder is created if needed. If the log file cannot be opened, a
    NullHandler is added and the app runs without file logging.

    Returns:
        The application logger.
    """
    logger = logging.getLogger("gooby_rcon")
    if logger.handlers:
        return logger

    logger.setLevel(logging.DEBUG)
    try:
        handler = _open_log_handler()
    except OSError:
        logger.addHandler(logging.NullHandler())
        return logger
    logger.addHandler(handler)
    return logger


def _open_log_handler() -> RotatingFileHandler:
    """Create the log folder and open the rotating log file.

    Returns:
        A file handler that writes to LOG_FILE.

    Raises:
        OSError: If the folder cannot be created or the file cannot be opened.
    """
    LOG_FILE.parent.mkdir(mode=USER_FOLDER_MODE, parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    handler = RotatingFileHandler(LOG_FILE, maxBytes=1_048_576, backupCount=3, encoding="utf-8")
    handler.setFormatter(formatter)
    return handler

log = logging.getLogger("gooby_rcon")

# GUI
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


class ConnectionState(Enum):
    """The connection lifecycle shown in the status bar."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"


@dataclass(frozen=True)
class ConnectionStyle:
    """Widget text and colors for one connection state."""

    status_text: str
    status_color: str
    button_text: str
    button_state: str
    button_bg: str
    button_fg: str
    button_active_bg: str


STATE_STYLES: dict[ConnectionState, ConnectionStyle] = {
    ConnectionState.DISCONNECTED: ConnectionStyle(
        "● Disconnected", MC_RED, "Connect", "normal", MC_GREEN, "#000000", "#33cc33"
    ),
    ConnectionState.CONNECTING: ConnectionStyle(
        "● Connecting…", MC_YELLOW, "Connecting…", "disabled", MC_BORDER, MC_GRAY, MC_BORDER
    ),
    ConnectionState.CONNECTED: ConnectionStyle(
        "● Connected", MC_GREEN, "Disconnect", "normal", MC_RED, MC_TEXT, "#cc3333"
    ),
}


@dataclass(frozen=True)
class UiMessage:
    """A message from a background thread to the Tkinter main thread.

    Attributes:
        kind: One of connected, connect_failed, auth_failed, response, error or
            disconnected.
        payload: The new client for connected, otherwise display text.
        client: The client that produced a command result. None for connect
            results and for errors raised before any client exists.
    """
    kind: str
    payload: object
    client: RCONClient | None = None


class SessionPickerDialog(tk.Toplevel):
    """Display saved connection profiles and their edit controls."""

    def __init__(
        self,
        parent: tk.Misc,
        sessions: list[SessionProfile],
        active_index: int,
        on_select: Callable[[int], bool],
        on_edit: Callable[[int], None],
    ):
        """Create a picker for up to five connection profiles."""
        super().__init__(parent)
        self.title("Select Session")
        self.resizable(False, False)
        self.configure(bg=MC_PANEL)
        self.grab_set()

        self._sessions = sessions
        self._active_index = active_index
        self._on_select = on_select
        self._on_edit = on_edit

        tk.Label(
            self,
            text="Select RCON Session",
            bg=MC_PANEL,
            fg=MC_GOLD,
            font=(*FONT_BOLD[:2], "bold"),
        ).pack(pady=(14, 8), padx=14)

        self._rows_frame = tk.Frame(self, bg=MC_PANEL)
        self._rows_frame.pack(fill="x", padx=12)
        self._build_rows()

        tk.Button(
            self,
            text="Close",
            command=self.destroy,
            bg=MC_BORDER,
            fg=MC_TEXT,
            activebackground="#555",
            font=FONT_UI,
            relief="flat",
            padx=18,
            pady=4,
            cursor="hand2",
        ).pack(pady=(10, 14))

        self._center(parent)

    def _build_rows(self) -> None:
        """Build the five session rows."""
        for child in self._rows_frame.winfo_children():
            child.destroy()

        for session_index in range(MAX_SESSIONS):
            has_session = session_index < len(self._sessions)
            session = (
                self._sessions[session_index]
                if has_session
                else SessionProfile(session_name=f"Session {session_index + 1}")
            )
            row_frame = tk.Frame(self._rows_frame, bg=MC_PANEL)
            row_frame.pack(fill="x", pady=3)

            icon_color = MC_GREEN if session_index == self._active_index else MC_GRAY
            tk.Button(
                row_frame,
                text="●",
                command=lambda index=session_index: self._select(index),
                bg=MC_PANEL,
                fg=icon_color,
                activebackground=MC_PANEL,
                activeforeground=icon_color,
                font=FONT_BOLD,
                width=2,
                relief="flat",
                borderwidth=0,
                highlightthickness=0,
                padx=0,
                pady=0,
                cursor="hand2",
            ).pack(side="left", padx=(0, 6))

            tk.Button(
                row_frame,
                text=session.session_name if has_session else "Empty Session",
                command=lambda index=session_index: self._select(index),
                bg=MC_INPUT_BG,
                fg=MC_TEXT,
                activebackground=MC_GREEN,
                activeforeground="#000",
                anchor="w",
                font=FONT_UI,
                relief="flat",
                width=25,
                padx=10,
                pady=5,
                cursor="hand2",
            ).pack(side="left", fill="x", expand=True)

            tk.Button(
                row_frame,
                text="✎",
                command=lambda index=session_index: self._on_edit(index),
                bg=MC_PANEL,
                fg=MC_GOLD,
                activebackground=MC_BORDER,
                activeforeground=MC_GOLD,
                font=FONT_BOLD,
                relief="flat",
                width=3,
                padx=4,
                pady=4,
                cursor="hand2",
            ).pack(side="right", padx=(6, 0))

    def _select(self, session_index: int) -> None:
        """Select a saved profile or edit an unused slot."""
        if session_index >= len(self._sessions):
            self._on_edit(session_index)
            return
        if self._on_select(session_index):
            self.destroy()

    def update_session(self, session_index: int, profile: SessionProfile) -> None:
        """Update a profile row after editing."""
        while len(self._sessions) <= session_index:
            self._sessions.append(SessionProfile(session_name=f"Session {len(self._sessions) + 1}"))
        self._sessions[session_index] = profile
        self._build_rows()

    def _center(self, parent: tk.Misc) -> None:
        """Center the dialog over its parent window."""
        self.update_idletasks()
        center_x = parent.winfo_x() + (parent.winfo_width() - self.winfo_width()) // 2
        center_y = parent.winfo_y() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{center_x}+{center_y}")


class OptionsDialog(tk.Toplevel):
    """Modal dialog for configuring a connection profile."""
    def __init__(
        self,
        parent: tk.Misc,
        profile: SessionProfile,
        on_save: Callable[[SessionProfile], None],
    ):
        """Create the settings dialog and build its fields."""
        super().__init__(parent)
        self.title("Options")
        self.resizable(False, False)
        self.configure(bg=MC_PANEL)
        self.grab_set()

        self._on_save = on_save
        self._vars: dict[str, tk.StringVar] = {}

        fields = [
            ("Session Name", "session_name", False),
            ("Host / IP", "host", False),
            ("Port", "port", False),
            ("Password", "password", True),
        ]

        pad = {"padx": 12, "pady": 6}
        initial_values = {
            "session_name": profile.session_name,
            "host": profile.host,
            "port": str(profile.port),
            "password": profile.password,
        }

        tk.Label(
            self,
            text="RCON Connection Settings",
            bg=MC_PANEL,
            fg=MC_GOLD,
            font=(*FONT_BOLD[:2], "bold"),
        ).grid(row=0, column=0, columnspan=2, pady=(14, 8), padx=12)

        self._save_password_var = tk.BooleanVar(value=profile.save_password)

        for row_index, (label, key, secret) in enumerate(fields, start=1):
            tk.Label(self, text=f"{label}:", bg=MC_PANEL, fg=MC_TEXT, font=FONT_UI).grid(
                row=row_index,
                column=0,
                sticky="e",
                **pad,
            )

            var = tk.StringVar(value=initial_values[key])
            self._vars[key] = var

            show = "*" if secret else ""
            entry = tk.Entry(
                self,
                textvariable=var,
                show=show,
                width=28,
                bg=MC_INPUT_BG,
                fg=MC_TEXT,
                insertbackground=MC_GREEN,
                relief="flat",
                highlightthickness=1,
                highlightcolor=MC_GREEN,
                highlightbackground=MC_BORDER,
                font=FONT_CONSOLE,)
            entry.grid(row=row_index, column=1, sticky="w", **pad)

        self._build_save_password_checkbox(len(fields) + 1)

        btn_frame = tk.Frame(self, bg=MC_PANEL)
        btn_frame.grid(row=len(fields) + 2, column=0, columnspan=2, pady=(4, 14))

        tk.Button(
            btn_frame,
            text="Save",
            command=self._save,
            bg=MC_GREEN,
            fg="#000000",
            activebackground="#33cc33",
            font=FONT_BOLD,
            relief="flat",
            padx=18,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=8)

        tk.Button(
            btn_frame,
            text="Cancel",
            command=self.destroy,
            bg=MC_BORDER,
            fg=MC_TEXT,
            activebackground="#555",
            font=FONT_UI,
            relief="flat",
            padx=18,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=8)

        self._center(parent)

    def _build_save_password_checkbox(self, row: int) -> None:
        """Add the checkbox that decides whether the password is written to disk.

        Args:
            row: Grid row for the checkbox.
        """
        tk.Checkbutton(
            self,
            text=SAVE_PASSWORD_LABEL,
            variable=self._save_password_var,
            bg=MC_PANEL,
            fg=MC_TEXT,
            selectcolor=MC_INPUT_BG,
            activebackground=MC_PANEL,
            activeforeground=MC_TEXT,
            font=FONT_UI,
        ).grid(row=row, column=0, columnspan=2, sticky="w", padx=12, pady=(0, 4))

    def _save(self) -> None:
        """Validate the edited values and pass a new profile to the callback."""
        host = self._vars["host"].get().strip()
        if not host:
            messagebox.showerror("Validation", "Host cannot be empty.", parent=self)
            return
        try:
            port = parse_port(self._vars["port"].get())
        except ValueError:
            messagebox.showerror("Validation", "Port must be 1–65535.", parent=self)
            return
        profile = SessionProfile(
            session_name=self._vars["session_name"].get().strip() or DEFAULT_SESSION_NAME,
            host=host,
            port=port,
            password=self._vars["password"].get(),
            save_password=self._save_password_var.get(),
        )
        self._on_save(profile)
        self.destroy()

    def _center(self, parent: tk.Misc) -> None:
        """Center the dialog over its parent window."""
        self.update_idletasks()
        center_x = parent.winfo_x() + (parent.winfo_width() - self.winfo_width()) // 2
        center_y = parent.winfo_y() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{center_x}+{center_y}")

class GoobyRCON(tk.Tk):
    """Main application window."""
    POLL_INTERVAL_MS = 100

    def __init__(self, migration_notice: str | None = None):
        """Initialize the main UI, state, and background queues.

        Args:
            migration_notice: Console line about moving the old settings file.
                None when there is nothing to report.
        """
        super().__init__()
        self.title("Gooby_RCON")
        self.geometry("900x600")
        self.minsize(700, 450)
        self.configure(bg=MC_BG)
        self._set_window_icon()
        self._protocol_on_delete()

        self._sessions, self._active_session_index = load_sessions()
        self._settings: SessionProfile = self._sessions[self._active_session_index]
        self._password_was_prompted = False
        self._rcon: RCONClient | None = None
        self._command_worker: CommandWorker | None = None
        self._state = ConnectionState.DISCONNECTED
        self._ui_queue: queue.Queue[UiMessage] = queue.Queue(maxsize=MAX_UI_MESSAGES)
        self._history: deque[str] = deque(maxlen=MAX_HISTORY_ENTRIES)
        self._hist_idx = -1

        self._build_menu()
        self._build_ui()
        self._set_state(ConnectionState.DISCONNECTED)
        self._schedule_queue_drain()

        self._log_to_console("Gooby RCON started. Go to Options → Options to configure your server.\n", 
                             color=MC_GRAY,)
        if migration_notice is not None:
            self._log_to_console(f"{migration_notice}\n", color=MC_GOLD)
        log.info("Application started.")

    def _set_window_icon(self) -> None:
        """Apply the custom app icon when the icon file exists."""
        if not ICON_FILE.exists():
            return

        try:
            self.iconbitmap(default=str(ICON_FILE))
        except tk.TclError:
            log.warning("Could not apply custom window icon from %s", ICON_FILE)

    def _build_menu(self) -> None:
        """Create the app menu bar."""
        menubar = tk.Menu(self, bg=MC_PANEL, fg=MC_TEXT, activebackground=MC_GREEN, activeforeground="#000")

        options_menu = tk.Menu(menubar, tearoff=0, bg=MC_PANEL, fg=MC_TEXT, activebackground=MC_GREEN, activeforeground="#000")
        options_menu.add_command(label="Options…", command=self._open_options)
        options_menu.add_separator()
        options_menu.add_command(label="Clear Console", command=self._clear_console)
        options_menu.add_separator()
        options_menu.add_command(label="Exit", command=self._on_exit)

        help_menu = tk.Menu(menubar, tearoff=0, bg=MC_PANEL, fg=MC_TEXT, activebackground=MC_GREEN, activeforeground="#000")
        help_menu.add_command(label="Report Issue", command=lambda: self._open_help_link(ISSUES_LINK))
        help_menu.add_command(label="Go To Wiki", command=lambda: self._open_help_link(WIKI_LINK))

        menubar.add_cascade(label="Options", menu=options_menu)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.config(menu=menubar)

    def _open_help_link(self, url: str) -> None:
        """Open a project support or documentation URL in the default browser."""
        try:
            webbrowser.open_new(url)
        except Exception as exc:  # pragma: no cover - UI fallback
            log.exception("Failed to open help URL: %s", url)
            messagebox.showerror("Help Link", f"Could not open the link:\n{url}\n\nError: {exc}", parent=self)

    def _build_ui(self) -> None:
        """Construct the app layout."""
        self._build_status_bar()
        self._build_console()
        self._build_input_row()

    def _build_status_bar(self) -> None:
        """Create the top status strip."""
        status_frame = tk.Frame(self, bg=MC_PANEL, height=32)
        status_frame.pack(fill="x", side="top")
        status_frame.pack_propagate(False)

        tk.Label(status_frame, text="⛏  Gooby RCON", bg=MC_PANEL, fg=MC_GOLD, font=(*FONT_UI[:1], 11, "bold")).pack(side="left", padx=12)

        self._status_label = tk.Label(status_frame, text="● Disconnected", bg=MC_PANEL, fg=MC_RED, font=FONT_UI)
        self._status_label.pack(side="left", padx=8)

        self._host_label = tk.Label(status_frame, text="", bg=MC_PANEL, fg=MC_GRAY, font=FONT_UI)
        self._host_label.pack(side="left", padx=4)

        self._conn_btn = tk.Button(
            status_frame,
            text="Connect",
            command=self._toggle_connection,
            bg=MC_GREEN,
            fg="#000000",
            activebackground="#33cc33",
            font=FONT_BOLD,
            relief="flat",
            padx=14,
            pady=2,
            cursor="hand2",)
        self._conn_btn.pack(side="right", padx=12, pady=4)

    def _build_console(self) -> None:
        """Create the main console display."""
        console_frame = tk.Frame(self, bg=MC_CONSOLE)
        console_frame.pack(fill="both", expand=True, padx=0, pady=0)

        self._console = scrolledtext.ScrolledText(
            console_frame,
            bg=MC_CONSOLE,
            fg=MC_TEXT,
            font=FONT_CONSOLE,
            relief="flat",
            state="disabled",
            wrap="word",
            cursor="arrow",
            selectbackground="#2a4a2a",
            insertbackground=MC_GREEN,
            borderwidth=0,
            padx=8,
            pady=6,)
        self._console.pack(fill="both", expand=True)

        for tag, color in [
            ("green", MC_GREEN),
            ("yellow", MC_YELLOW),
            ("red", MC_RED),
            ("aqua", MC_AQUA),
            ("gray", MC_GRAY),
            ("gold", MC_GOLD),
            ("white", MC_TEXT),
        ]:
            self._console.tag_config(tag, foreground=color)

    def _build_input_row(self) -> None:
        """Create the command input row and send button."""
        input_frame = tk.Frame(self, bg=MC_BG, pady=6)
        input_frame.pack(fill="x", side="bottom")

        tk.Label(input_frame, text=">", bg=MC_BG, fg=MC_GREEN, font=(*FONT_CONSOLE[:1], 13, "bold")).pack(side="left", padx=(10, 4))

        self._cmd_var = tk.StringVar()
        self._cmd_entry = tk.Entry(
            input_frame,
            textvariable=self._cmd_var,
            bg=MC_INPUT_BG,
            fg=MC_GREEN,
            insertbackground=MC_GREEN,
            relief="flat",
            font=FONT_CONSOLE,
            highlightthickness=1,
            highlightcolor=MC_GREEN,
            highlightbackground=MC_BORDER,
            disabledbackground=MC_INPUT_BG,
            disabledforeground=MC_GRAY,)
        self._cmd_entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 6))
        self._cmd_entry.bind("<Return>", self._on_send)
        self._cmd_entry.bind("<Up>", self._history_up)
        self._cmd_entry.bind("<Down>", self._history_down)
        self._cmd_entry.bind("<Tab>", lambda event: "break")

        self._send_btn = tk.Button(
            input_frame,
            text="Send",
            command=self._on_send,
            bg=MC_GREEN,
            fg="#000000",
            activebackground="#33cc33",
            font=FONT_BOLD,
            relief="flat",
            padx=16,
            pady=4,
            cursor="hand2",)
        self._send_btn.pack(side="right", padx=(0, 10))

        self._cmd_entry.focus_set()

    # ── Options/Settings Dialog
    def _open_options(self) -> None:
        """Open the saved session picker."""
        picker = SessionPickerDialog(
            self,
            self._sessions,
            self._active_session_index,
            self._select_session,
            lambda session_index: self._edit_session(session_index, picker),
        )

    def _select_session(self, session_index: int) -> bool:
        """Activate a saved session and return whether the picker may close."""
        if self._state is not ConnectionState.DISCONNECTED:
            messagebox.showerror(
                "Connection Active",
                "Disconnect or wait for the connection attempt to finish before changing sessions.",
                parent=self,
            )
            return False

        self._active_session_index = session_index
        self._settings = self._sessions[session_index]
        self._password_was_prompted = False
        self._save_profiles()
        self._log_to_console(
            f"Selected session: {self._settings.session_name}\n",
            color=MC_GOLD,
        )
        return True

    def _save_profiles(self) -> bool:
        """Save every profile and the active index, showing an error dialog on failure.

        Returns:
            True if the file was written. False if the save failed; the change
            is still used for the rest of this run.
        """
        try:
            save_sessions(self._sessions, self._active_session_index)
        except SettingsError as exc:
            messagebox.showerror(
                "Save Failed",
                f"{exc}\n\nThe change is kept until Gooby_RCON closes.",
                parent=self,
            )
            return False
        return True

    def _edit_session(
        self,
        session_index: int,
        picker: SessionPickerDialog,
    ) -> None:
        """Open the editor for one saved or unused session slot."""
        if session_index < len(self._sessions):
            profile = self._sessions[session_index]
        else:
            profile = SessionProfile(session_name=f"Session {session_index + 1}")

        def on_save(new_profile: SessionProfile) -> None:
            picker.update_session(session_index, new_profile)
            if session_index == self._active_session_index:
                self._settings = new_profile
                self._password_was_prompted = False
            if self._save_profiles():
                self._log_to_console("Session saved.\n", color=MC_GOLD)

        OptionsDialog(picker, profile, on_save)
    # ── Connection Management
    def _toggle_connection(self):
        """Connect or disconnect based on the current connection state."""
        if self._state is ConnectionState.CONNECTED:
            self._disconnect()
        elif self._state is ConnectionState.DISCONNECTED:
            self._connect()

    def _connect(self):
        """Attempt to establish an RCON connection using the active profile.

        Asks for the password first if none is in memory. Cancelling, or
        entering nothing, ends the attempt without an error.
        """
        host = self._settings.host
        port = self._settings.port

        if not host:
            messagebox.showerror("Config Error", "No host configured.\nGo to Options → Options.")
            return
        password = self._password_for_attempt()
        if password is None:
            return

        self._log_to_console(f"Connecting to {host}:{port}…\n", color=MC_YELLOW)
        self._set_state(ConnectionState.CONNECTING)

        def _worker():
            try:
                client = RCONClient(host, port, password)
                client.connect()
                self._ui_queue.put(UiMessage("connected", client))
            except RCONAuthError as exc:
                self._ui_queue.put(UiMessage("auth_failed", str(exc)))
            except (RCONConnectionError, RCONError) as exc:
                self._ui_queue.put(UiMessage("connect_failed", str(exc)))
            except Exception as exc:
                log.exception("Unexpected error during connect")
                self._ui_queue.put(UiMessage("connect_failed", f"Unexpected error: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _password_for_attempt(self) -> str | None:
        """Return the password for this attempt, asking the user if none is in memory.

        The entered password is kept for the active profile until the app closes.
        It is written to disk after a successful login, and only if the profile
        saves passwords. Call from the UI thread only.

        Returns:
            The password, or None if the user cancelled, entered nothing, or
            changed the active profile while the prompt was open.
        """
        profile = self._settings
        if profile.password:
            return profile.password
        entered = simpledialog.askstring(
            "RCON Password",
            f"Password for {profile.session_name}:",
            show="*",
            parent=self,
        )
        if entered is None or self._settings is not profile:
            return None
        if not entered:
            self._log_to_console("No password entered. Connection not started.\n", color=MC_YELLOW)
            return None
        self._remember_password(entered)
        self._password_was_prompted = True
        return entered

    def _remember_password(self, password: str) -> None:
        """Keep a password in memory for the active profile. Call from the UI thread only.

        Args:
            password: The password to keep, or an empty string to forget it.
        """
        self._sessions[self._active_session_index] = self._settings.with_password(password)
        self._settings = self._sessions[self._active_session_index]

    def _forget_unsaved_password(self) -> None:
        """Clear the active profile's password if it has not been written to disk."""
        if self._settings.save_password and not self._password_was_prompted:
            return
        self._remember_password("")
        self._password_was_prompted = False

    def _save_prompted_password(self) -> None:
        """Write a prompted password to disk if the active profile saves passwords."""
        if self._password_was_prompted and self._settings.save_password:
            self._save_profiles()
        self._password_was_prompted = False

    def _disconnect(self):
        """Stop the command worker, close the active RCON session and reset the UI status."""
        if self._command_worker is not None:
            self._command_worker.stop()
            self._command_worker = None
        if self._rcon:
            try:
                self._rcon.close()
            except Exception:
                pass
            self._rcon = None
        self._set_state(ConnectionState.DISCONNECTED)
        self._log_to_console("Disconnected.\n", color=MC_YELLOW)

    def _on_connected(self, client: RCONClient):
        """Update the app state after a successful RCON connection.

        Args:
            client: The authenticated client. Its host and port are shown.
        """
        self._rcon = client
        self._start_command_worker(client)
        self._set_state(ConnectionState.CONNECTED)
        self._host_label.config(text=f"{client.host}:{client.port}")
        self._log_to_console(
            f"Connected to {client.host}:{client.port}\n", color=MC_GREEN
        )
        self._cmd_entry.focus_set()
        self._save_prompted_password()

    def _start_command_worker(self, client: RCONClient) -> None:
        """Start the command worker for one connection.

        Each result is tagged with the client it came from, so a result from an
        earlier connection is ignored once that connection is no longer active.

        Args:
            client: The connected client the worker runs commands on.
        """
        def on_result(kind: str, payload: str) -> None:
            self._ui_queue.put(UiMessage(kind, payload, client))

        self._command_worker = CommandWorker(client, on_result)
        self._command_worker.start()

    def _set_state(self, state: ConnectionState) -> None:
        """Set the connection state and refresh every control that shows it.

        This is the only place that changes the status label, connect button,
        command entry, send button, and the host label when disconnected.

        Args:
            state: The new connection state.
        """
        self._state = state
        style = STATE_STYLES[state]
        self._status_label.config(text=style.status_text, fg=style.status_color)
        self._conn_btn.config(
            state=style.button_state,
            text=style.button_text,
            bg=style.button_bg,
            fg=style.button_fg,
            activebackground=style.button_active_bg,
        )
        entry_state = "normal" if state is ConnectionState.CONNECTED else "disabled"
        self._cmd_entry.config(state=entry_state)
        self._send_btn.config(state=entry_state)
        if state is ConnectionState.DISCONNECTED:
            self._host_label.config(text="")

    # ── User Command Sending
    def _on_send(self, event=None):
        """Submit the current command to the command worker and echo it once accepted.

        The entry keeps its text if the worker refuses the command.
        """
        if self._state is not ConnectionState.CONNECTED or self._command_worker is None:
            return "break"
        cmd = self._cmd_var.get().strip()
        if not cmd:
            return "break"
        if not self._command_worker.submit(cmd):
            self._log_to_console(
                "Too many pending commands. Wait for the server to respond.\n",
                color=MC_YELLOW,
            )
            return "break"

        self._log_to_console(f"> {cmd}\n", color=MC_AQUA)
        if not self._history or self._history[-1] != cmd:
            self._history.append(cmd)
        self._hist_idx = -1
        self._cmd_var.set("")
        return "break"

    # ── Command History
    def _history_up(self, event):
        """Move backward through the command history for the input box."""
        if not self._history:
            return "break"
        if self._hist_idx == -1:
            self._hist_idx = len(self._history) - 1
        elif self._hist_idx > 0:
            self._hist_idx -= 1
        self._cmd_var.set(self._history[self._hist_idx])
        self._cmd_entry.icursor("end")
        return "break"

    def _history_down(self, event):
        """Move forward through the command history or clear the input."""
        if self._hist_idx == -1:
            return "break"
        self._hist_idx += 1
        if self._hist_idx >= len(self._history):
            self._hist_idx = -1
            self._cmd_var.set("")
        else:
            self._cmd_var.set(self._history[self._hist_idx])
        self._cmd_entry.icursor("end")
        return "break"

    # ── Console Output Rendering
    def _log_to_console(self, text: str, color: str = MC_TEXT):
        """Append timestamped text to the console. Call from the UI thread only.

        The view follows new output only if it was already at the bottom, so a
        user reading older lines is not interrupted.
        """
        timestamp = datetime.now().strftime("[%H:%M:%S] ")
        tag_map = {
            MC_GREEN:  "green",
            MC_YELLOW: "yellow",
            MC_RED:    "red",
            MC_AQUA:   "aqua",
            MC_GRAY:   "gray",
            MC_GOLD:   "gold",
            MC_TEXT:   "white",
        }
        tag = tag_map.get(color, "white")
        was_at_bottom = self._console.yview()[1] >= 1.0

        self._console.config(state="normal")
        self._console.insert("end", timestamp, "gray")
        self._console.insert("end", text, tag)
        self._trim_console()
        self._console.config(state="disabled")
        if was_at_bottom:
            self._console.see("end")

    def _trim_console(self) -> None:
        """Delete all console lines beyond MAX_CONSOLE_LINES, oldest first.

        The console must be in the normal state. One message can add thousands
        of lines, so every excess line is removed in a single delete.
        """
        line_count = int(self._console.index("end-1c").split(".")[0])
        excess_lines = line_count - MAX_CONSOLE_LINES
        if excess_lines <= 0:
            return
        self._console.delete("1.0", f"{excess_lines + 1}.0")

    def _clear_console(self):
        """Clear the visible console text while preserving the UI state."""
        self._console.config(state="normal")
        self._console.delete("1.0", "end")
        self._console.config(state="disabled")
        self._log_to_console("Console cleared.\n", color=MC_GRAY)

    # ── UI Queue Draining
    def _schedule_queue_drain(self):
        """Keep polling the UI work queue so background tasks can update the GUI."""
        self._drain_queue()
        self.after(self.POLL_INTERVAL_MS, self._schedule_queue_drain)

    def _drain_queue(self):
        """Handle up to MAX_MESSAGES_PER_TICK queued messages, so one tick cannot freeze the window."""
        for _ in range(MAX_MESSAGES_PER_TICK):
            try:
                message = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            self._handle_message(message)

    def _handle_message(self, message: UiMessage) -> None:
        """Dispatch background thread updates to the appropriate UI behavior.

        Messages from a command's client are ignored once that client is no
        longer the active one, so a late result cannot change a newer connection.

        Args:
            message: The message taken from the UI queue.
        """
        if message.client is not None and message.client is not self._rcon:
            log.debug(f"Ignored {message.kind} message from an inactive connection")
            return

        if message.kind == "connected":
            self._on_connected(message.payload)

        elif message.kind == "response":
            self._log_to_console(message.payload + "\n", color=MC_TEXT)

        elif message.kind == "connect_failed":
            self._log_to_console(f"ERROR: {message.payload}\n", color=MC_RED)
            log.error(f"UI error message: {message.payload}")
            self._set_state(ConnectionState.DISCONNECTED)

        elif message.kind == "auth_failed":
            self._log_to_console(f"ERROR: {message.payload}\n", color=MC_RED)
            log.error(f"UI error message: {message.payload}")
            self._forget_unsaved_password()
            self._set_state(ConnectionState.DISCONNECTED)

        elif message.kind == "error":
            self._log_to_console(f"ERROR: {message.payload}\n", color=MC_RED)
            log.error(f"UI error message: {message.payload}")

        elif message.kind == "disconnected":
            self._log_to_console(f"Lost connection: {message.payload}\n", color=MC_RED)
            log.warning(f"Disconnected: {message.payload}")
            self._disconnect()

    # ── Cleanup and Exit Handling
    def _protocol_on_delete(self):
        """Route the window-close action through the app exit handler."""
        self.protocol("WM_DELETE_WINDOW", self._on_exit)

    def _on_exit(self):
        """Close the active connection and exit the application cleanly."""
        log.info("Exiting application.")
        self._disconnect()
        self.destroy()

# ── Application Entry Point
def _migration_notice() -> str | None:
    """Move legacy settings and describe the result for the console.

    Returns:
        A line saying the settings moved, or that an old file was left behind.
        None if there was no old file.
    """
    if migrate_legacy_settings():
        return f"Settings moved to {SETTINGS_FILE.parent}"
    if LEGACY_SETTINGS_FILE.exists() and LEGACY_SETTINGS_FILE != SETTINGS_FILE:
        return f"Old settings file not used: {LEGACY_SETTINGS_FILE}. It may contain passwords. See {LOG_FILE} for details."
    return None


def main() -> None:
    """Configure logging, move legacy settings and run the Gooby_RCON window."""
    setup_logging()
    app = GoobyRCON(migration_notice=_migration_notice())
    app.mainloop()


if __name__ == "__main__":
    main()
