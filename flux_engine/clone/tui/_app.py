# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""The Textual app of ``fluxsim clone tui`` (ADR 0045 section 5).

This module imports Textual at module scope, so only :func:`flux_engine.clone.tui.run_tui` imports
it, and only after it has found the extra installed. What is shown and done is
:mod:`flux_engine.clone.tui._model`'s; this module lays it out. Every text goes to a widget as a
:class:`rich.text.Text`, never as markup, so a name that looks like markup is shown as it is.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, List, Optional

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Input, Static

from flux_engine.clone.tui import _model

__all__ = ["CloneApp"]

_REFRESH_SECONDS = 1.0


class Palette(Input):
    """The ``:`` command line, hidden until asked for."""


class DetailScreen(Screen[None]):
    """One clone's detail: its view, its last request, its badge and receipt digest."""

    BINDINGS = [Binding("escape", "back", "back")]
    # The hidden command line must not take the keys until `:` shows it.
    AUTO_FOCUS = ""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="detail", markup=False)
        yield Static("", id="message", markup=False)
        yield Palette(placeholder=_model.PALETTE_HINT, id="palette")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(Palette).display = False
        self.sub_title = "clone detail"
        self.show()

    def action_back(self) -> None:
        bar = self.query_one(Palette)
        if bar.display:  # escape closes the command line first
            bar.display = False
            self.set_focus(None)
            return
        self.app.pop_screen()

    def show(self) -> None:
        model: _model.ClonesModel = self.app.model  # type: ignore[attr-defined]
        entry = model.entries.get(self.path)
        text = (
            "the clone is gone from the root"
            if entry is None
            else "\n".join(_model.detail_lines(entry))
        )
        try:
            self.query_one("#detail", Static).update(Text(text))
        except NoMatches:  # pushed but not composed yet: on_mount shows it
            pass


class CloneApp(App[None]):
    """The list of clones under a root, a clone's detail, and a ``:`` palette for the actions."""

    TITLE = "fluxsim clone tui"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("colon", "palette", "command"),
        Binding("r", "rescan", "rescan"),
        Binding("question_mark", "keys", "keys"),
    ]
    CSS = """
    #message { height: auto; padding: 0 1; }
    #detail { padding: 1 2; }
    Palette { dock: bottom; }
    """

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        super().__init__()
        self.model = _model.ClonesModel(root)
        self.read_only, self._note = _model.effective_read_only(read_only)
        self.last_message = ""
        self._reading = threading.Lock()
        self._columns: List[Any] = []

    # -- layout --------------------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(id="clones", cursor_type="row", zebra_stripes=True)
        yield Static("", id="message", markup=False)
        yield Palette(placeholder=_model.PALETTE_HINT, id="palette")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        for heading in _model.HEADINGS:
            self._columns.append(table.add_column(Text(heading)))
        self.query_one(Palette).display = False
        mode = "read-only" if self.read_only else "actions on"
        self.sub_title = f"{_model.shown(self.model.root)}  ({mode})"
        if self._note:
            self.say(self._note)
        table.focus()
        self.run_worker(self._load, thread=True, group="refresh")
        self.set_interval(_REFRESH_SECONDS, self._tick)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> Optional[bool]:
        if action == "palette" and self.read_only:
            return False
        return True

    # -- keeping current -----------------------------------------------------------------------

    def _load(self) -> None:
        with self._reading:
            self.model.scan()
        self.call_from_thread(self.redraw)
        self._say_cut_short()

    def _say_cut_short(self) -> None:
        """Say on the message line that a scan left something unread, when it did."""
        if self.model.reasons:
            self._said("the list is cut short: " + "; ".join(self.model.reasons))

    def _tick(self) -> None:
        # One reading at a time: a tick that finds the last one still running waits for the next.
        if self._reading.locked():
            return
        self.run_worker(self._step, thread=True, group="refresh")

    def _step(self) -> None:
        with self._reading:
            rescanned = self.model.refresh()
        self.call_from_thread(self.redraw)
        if rescanned:
            self._say_cut_short()

    def _table(self) -> DataTable[Any]:
        """The list's table, which is on the base screen whatever screen is showing."""
        return self.screen_stack[0].query_one(DataTable)

    def redraw(self) -> None:
        try:
            table = self._table()
        except NoMatches:  # the app is closing
            return
        entries = self.model.ordered()
        keys = [str(entry.path) for entry in entries]
        if keys == [row.key.value for row in table.ordered_rows]:
            # The same clones: change the cells in place, so the cursor and the scroll stay put.
            for entry in entries:
                for column, cell in zip(self._columns, _model.list_cells(entry), strict=True):
                    table.update_cell(str(entry.path), column, Text(cell))
        else:
            keep = self.selected()
            table.clear()
            for entry in entries:
                cells = (Text(cell) for cell in _model.list_cells(entry))
                table.add_row(*cells, key=str(entry.path))
            if keep is not None and str(keep) in keys:
                table.move_cursor(row=keys.index(str(keep)))
        screen = self.screen
        if isinstance(screen, DetailScreen):
            screen.show()

    def selected(self) -> Optional[Path]:
        """The clone the keys act on: the one in the detail, else the one under the list's cursor."""
        screen = self.screen
        if isinstance(screen, DetailScreen):
            return screen.path
        table = self._table()
        if table.row_count == 0:
            return None
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except Exception:
            return None
        return None if key is None else Path(key)

    # -- messages ------------------------------------------------------------------------------

    def say(self, text: str) -> None:
        self.last_message = text
        self.screen.query_one("#message", Static).update(Text(text))

    def _said(self, text: str) -> None:
        self.call_from_thread(self.say, text)

    # -- keys ----------------------------------------------------------------------------------

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.action_open()

    def action_open(self) -> None:
        if isinstance(self.screen, DetailScreen):
            return
        chosen = self.selected()
        if chosen is not None:
            self.push_screen(DetailScreen(chosen))

    def action_rescan(self) -> None:
        self.say("looking for clones again")
        self.run_worker(self._load, thread=True, group="refresh")

    def keys_text(self) -> str:
        keys: List[str] = ["enter open", "esc back", "r rescan", "? keys", "q quit"]
        if self.read_only:
            keys.append("read-only: no actions")
        else:
            keys.insert(2, f": command ({_model.PALETTE_HINT})")
        return "  ".join(keys)

    def action_keys(self) -> None:
        self.say(self.keys_text())

    def action_palette(self) -> None:
        if self.read_only:
            self.say(_model.READ_ONLY_REFUSAL)
            return
        if self.selected() is None:
            self.say("no clone to act on")
            return
        bar = self.screen.query_one(Palette)
        bar.value = ""
        bar.display = True
        bar.focus()

    def on_key(self, event: Any) -> None:
        if event.key == "colon" and self.read_only:
            # The binding is off in read-only, so the key reaches here: refuse it by name.
            self.say(_model.READ_ONLY_REFUSAL)
            event.stop()
        elif event.key == "escape" and not isinstance(self.screen, DetailScreen):
            bar = self.screen.query_one(Palette)
            if bar.display:
                bar.display = False
                event.stop()
                self._focus_main()

    def _focus_main(self) -> None:
        if isinstance(self.screen, DetailScreen):
            self.screen.set_focus(None)
        else:
            self._table().focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        bar = event.input
        text = event.value
        bar.display = False
        self._focus_main()
        self.command(text)

    def command(self, text: str) -> None:
        """Run a palette line on the selected clone; the outcome is said on the message line."""
        if self.read_only:
            self.say(_model.READ_ONLY_REFUSAL)
            return
        try:
            action = _model.parse_command(text)
        except _model.CommandError as error:
            self.say(str(error))
            return
        target = self.selected()
        if target is None:
            self.say("no clone to act on")
            return
        self.say(f"{action.verb}: asked")
        self.run_worker(
            lambda: self._act(action, target), thread=True, exclusive=True, group="action"
        )

    def _act(self, action: _model.Action, target: Path) -> None:
        try:
            said = _model.run_action(action, target, read_only=self.read_only, root=self.model.root)
        except _model.READ_ERRORS as error:
            said = f"{action.verb}: {_model.shown(error)}"
        self._said(said)
        if action.verb in _model.CHANGES_THE_LIST:
            # A fork adds a clone and a collect may remove one: look at the root again, and keep
            # the outcome on the message line (a cut-short scan is said by the next rescan).
            with self._reading:
                self.model.scan()
            self.call_from_thread(self.redraw)
