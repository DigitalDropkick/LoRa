"""Keyboard and touch navigation for both Textual entry points."""

from textual.screen import ModalScreen
from textual.widgets import OptionList, Static


class Navigation(ModalScreen):
    BINDINGS = [("escape", "dismiss", "Cancel")]
    CSS = """
    Navigation {align:center middle; background:#000000 70%;}
    Navigation Static {width:94%; max-width:58; height:1; color:#74e4c1; background:#112738;}
    Navigation OptionList {width:94%; max-width:58; height:75%; background:#102737;
        border:round #74e4c1; scrollbar-size:1 1;}
    """

    def __init__(self, items):
        super().__init__()
        self.items = items

    def compose(self):
        yield Static(" ↑ ↓ Move   Enter Select   Esc Back")
        yield OptionList(*[title for title, _ in self.items])

    def on_mount(self):
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, event):
        event.stop()
        self.dismiss(self.items[event.option_index][1])
