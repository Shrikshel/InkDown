"""Curated color palettes for PDF output."""
from dataclasses import dataclass

@dataclass(frozen=True)
class Palette:
    name: str
    paper: str
    ink: str
    muted: str
    accent: str
    accent_soft: str
    border: str
    surface: str
    code_bg: str
    code_fg: str
    code_accent: str
    quote_bg: str
    table_head: str

PALETTES = {
    p.name.lower().replace(" ", "-"): p for p in [
        Palette("Crimson", "#fffdfd", "#292126", "#76656b", "#a52b48", "#f9e9ed", "#ead6dc", "#fff7f8", "#251a20", "#f6e9ed", "#ff829e", "#fcf1f3", "#f5e4e8"),
        Palette("Ocean", "#fcfeff", "#20313a", "#617783", "#087f9c", "#e4f5f8", "#d4e6eb", "#f4fafb", "#14262e", "#e3f2f3", "#65d4df", "#eff8fa", "#e1f0f3"),
        Palette("Forest", "#fcfdfb", "#29342b", "#68766a", "#42734a", "#eaf3e9", "#dbe6d8", "#f6faf4", "#1d2a20", "#e7f1e5", "#9bd17d", "#f0f6ed", "#e7efe3"),
        Palette("Lavender", "#fefcff", "#302b3b", "#766e83", "#7654a5", "#f0eafb", "#e4dcef", "#faf7fd", "#251f31", "#eee8fa", "#c6a8ff", "#f6f1fb", "#eee8f6"),
        Palette("Sunset", "#fffdfa", "#382c28", "#827064", "#bd5937", "#fff0e6", "#edddcf", "#fff8f1", "#30221e", "#f9e9dc", "#ffad72", "#fff5eb", "#f8eadc"),
        Palette("Emerald", "#fbfefc", "#25352f", "#64776e", "#14815f", "#e1f4ec", "#d1e7dc", "#f2faf6", "#172820", "#e2f4eb", "#74ddb1", "#edf8f2", "#e0f0e8"),
        Palette("Midnight", "#fbfcff", "#20283a", "#63708b", "#405caa", "#e9eefb", "#d8e0f1", "#f4f6fc", "#171d2b", "#e5ebfb", "#91adff", "#f0f3fb", "#e5eafa"),
        Palette("Nord", "#fcfdfd", "#2e3440", "#687482", "#5e81ac", "#e9eff5", "#d8e0e8", "#f4f7f8", "#2e3440", "#eceff4", "#88c0d0", "#eff4f6", "#e8edf1"),
        Palette("Dracula", "#fffefe", "#292633", "#716d7f", "#8061bd", "#f0ebfa", "#e2dcef", "#faf8fd", "#282433", "#f2effa", "#bd93f9", "#f6f1fc", "#eee9f5"),
        Palette("Monokai", "#fffefa", "#302f27", "#777466", "#8a7d16", "#f5f1d9", "#e8e2c6", "#fcfaee", "#272822", "#f8f8f2", "#a6e22e", "#faf6e7", "#f1edda"),
        Palette("Solarized", "#fdfbf6", "#35434a", "#718087", "#26889a", "#e4f1f1", "#dbe5e4", "#f7f6ef", "#073642", "#eee8d5", "#2aa198", "#f2f4eb", "#e9eee8"),
        Palette("Tokyo Night", "#fcfcff", "#292e42", "#6b718e", "#5a67b5", "#eceefe", "#dfe2f4", "#f5f5fc", "#1a1b26", "#d5d9ef", "#7aa2f7", "#f1f1fb", "#e9eafa"),
        Palette("Catppuccin", "#fffefe", "#363345", "#77738c", "#8064a7", "#f1ecf8", "#e6dfee", "#faf7fc", "#302d41", "#f4eff8", "#cba6f7", "#f7f2fa", "#f0eaf4"),
        Palette("Gruvbox", "#fdfbf6", "#3c3836", "#79716a", "#a04d35", "#f5e9dc", "#e6d8c7", "#f8f4eb", "#282828", "#ebdbb2", "#fabd2f", "#f6efe2", "#eee5d5"),
        Palette("Rose Pine", "#fdfbfa", "#393447", "#797487", "#a15f79", "#f5eaf0", "#e8dce3", "#faf5f5", "#26233a", "#e9e2ef", "#ebbcba", "#f8eff1", "#f1e8ec"),
        Palette("Sakura", "#fffdfd", "#392b34", "#806c77", "#bf587d", "#faeaf0", "#eed9e1", "#fff7f9", "#30232b", "#f8eaf0", "#ff9cbd", "#fcf0f4", "#f6e6ec"),
    ]
}

def list_palettes():
    return sorted(PALETTES)
