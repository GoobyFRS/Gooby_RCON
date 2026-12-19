"""Dialog windows for choosing and editing RCON connection profiles."""

import tkinter as tk
from tkinter import messagebox
from typing import Callable

from settings import DEFAULT_SESSION_NAME, MAX_SESSIONS, SessionProfile, parse_port
from theme import (
    FONT_BOLD,
    FONT_CONSOLE,
    FONT_UI,
    MC_BORDER,
    MC_GOLD,
    MC_GRAY,
    MC_GREEN,
    MC_INPUT_BG,
    MC_PANEL,
    MC_TEXT,
    make_button,
)

SAVE_PASSWORD_LABEL = "Save password (stored unencrypted on this computer)"

# Label text, key in the profile values, and whether the entry hides its text.
OPTION_FIELDS: tuple[tuple[str, str, bool], ...] = (
    ("Session Name", "session_name", False),
    ("Host / IP", "host", False),
    ("Port", "port", False),
    ("Password", "password", True),
)


def center_over_parent(window: tk.Toplevel, parent: tk.Misc) -> None:
    """Center a window over its parent window.

    Args:
        window: The window to move.
        parent: The window to center over.
    """
    window.update_idletasks()
    center_x = parent.winfo_x() + (parent.winfo_width() - window.winfo_width()) // 2
    center_y = parent.winfo_y() + (parent.winfo_height() - window.winfo_height()) // 2
    window.geometry(f"+{center_x}+{center_y}")


class SessionPickerDialog(tk.Toplevel):
    """Display saved connection profiles and their edit controls."""

    def __init__(
        self,
        parent: tk.Misc,
        sessions: list[SessionProfile],
        active_index: int,
        on_select: Callable[[int], bool],
        on_edit: Callable[[int], None],
    ) -> None:
        """Create a picker for up to five connection profiles.

        Args:
            parent: The window to center over.
            sessions: The saved profiles. The dialog updates this list.
            active_index: Index of the profile marked as active.
            on_select: Called with a profile index. Returns True if the picker
                may close.
            on_edit: Called with a profile index to open its editor.
        """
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

        make_button(self, "Close", self.destroy).pack(pady=(10, 14))

        center_over_parent(self, parent)

    def _build_rows(self) -> None:
        """Build the five session rows."""
        for child in self._rows_frame.winfo_children():
            child.destroy()

        for session_index in range(MAX_SESSIONS):
            self._build_row(session_index)

    def _build_row(self, session_index: int) -> None:
        """Build the select, name and edit buttons for one session slot.

        Args:
            session_index: Index of the slot. Slots past the saved profiles
                show as empty.
        """
        has_session = session_index < len(self._sessions)
        session = (
            self._sessions[session_index]
            if has_session
            else SessionProfile(session_name=f"Session {session_index + 1}")
        )
        row_frame = tk.Frame(self._rows_frame, bg=MC_PANEL)
        row_frame.pack(fill="x", pady=3)

        icon_color = MC_GREEN if session_index == self._active_index else MC_GRAY
        make_button(
            row_frame,
            "●",
            lambda index=session_index: self._select(index),
            bg=MC_PANEL,
            fg=icon_color,
            activebackground=MC_PANEL,
            activeforeground=icon_color,
            font=FONT_BOLD,
            width=2,
            borderwidth=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        ).pack(side="left", padx=(0, 6))

        make_button(
            row_frame,
            session.session_name if has_session else "Empty Session",
            lambda index=session_index: self._select(index),
            bg=MC_INPUT_BG,
            activebackground=MC_GREEN,
            activeforeground="#000",
            anchor="w",
            width=25,
            padx=10,
            pady=5,
        ).pack(side="left", fill="x", expand=True)

        make_button(
            row_frame,
            "✎",
            lambda index=session_index: self._on_edit(index),
            bg=MC_PANEL,
            fg=MC_GOLD,
            activebackground=MC_BORDER,
            activeforeground=MC_GOLD,
            font=FONT_BOLD,
            width=3,
            padx=4,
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


class OptionsDialog(tk.Toplevel):
    """Modal dialog for configuring a connection profile."""

    def __init__(
        self,
        parent: tk.Misc,
        profile: SessionProfile,
        on_save: Callable[[SessionProfile], None],
    ) -> None:
        """Create the settings dialog and build its fields.

        Args:
            parent: The window to center over.
            profile: The profile whose values fill the fields.
            on_save: Called with the new profile when the user saves.
        """
        super().__init__(parent)
        self.title("Options")
        self.resizable(False, False)
        self.configure(bg=MC_PANEL)
        self.grab_set()

        self._on_save = on_save
        self._vars: dict[str, tk.StringVar] = {}

        tk.Label(
            self,
            text="RCON Connection Settings",
            bg=MC_PANEL,
            fg=MC_GOLD,
            font=(*FONT_BOLD[:2], "bold"),
        ).grid(row=0, column=0, columnspan=2, pady=(14, 8), padx=12)

        self._save_password_var = tk.BooleanVar(value=profile.save_password)
        self._build_fields(profile)
        self._build_buttons()

        center_over_parent(self, parent)

    def _build_fields(self, profile: SessionProfile) -> None:
        """Add one labeled entry per field, then the save-password checkbox.

        Args:
            profile: The profile whose values fill the entries.
        """
        pad = {"padx": 12, "pady": 6}
        initial_values = {
            "session_name": profile.session_name,
            "host": profile.host,
            "port": str(profile.port),
            "password": profile.password,
        }

        for row_index, (label, key, secret) in enumerate(OPTION_FIELDS, start=1):
            tk.Label(self, text=f"{label}:", bg=MC_PANEL, fg=MC_TEXT, font=FONT_UI).grid(
                row=row_index,
                column=0,
                sticky="e",
                **pad,
            )

            field_var = tk.StringVar(value=initial_values[key])
            self._vars[key] = field_var

            entry = tk.Entry(
                self,
                textvariable=field_var,
                show="*" if secret else "",
                width=28,
                bg=MC_INPUT_BG,
                fg=MC_TEXT,
                insertbackground=MC_GREEN,
                relief="flat",
                highlightthickness=1,
                highlightcolor=MC_GREEN,
                highlightbackground=MC_BORDER,
                font=FONT_CONSOLE,
            )
            entry.grid(row=row_index, column=1, sticky="w", **pad)

        self._build_save_password_checkbox(len(OPTION_FIELDS) + 1)

    def _build_buttons(self) -> None:
        """Add the Save and Cancel buttons below the fields."""
        button_frame = tk.Frame(self, bg=MC_PANEL)
        button_frame.grid(row=len(OPTION_FIELDS) + 2, column=0, columnspan=2, pady=(4, 14))

        make_button(
            button_frame,
            "Save",
            self._save,
            bg=MC_GREEN,
            fg="#000000",
            activebackground="#33cc33",
            font=FONT_BOLD,
        ).pack(side="left", padx=8)

        make_button(button_frame, "Cancel", self.destroy).pack(side="left", padx=8)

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
