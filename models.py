from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(slots=True)
class Song:
    title: str
    artist: str
    album: str
    playing: bool
    cover_path: Optional[Path] = None

    def id(self) -> tuple[str, str]:
        """Egyedi azonosító a számhoz."""
        return (self.title, self.artist)

    @property
    def display_name(self) -> str:
        """Szép megjelenítés."""
        return f"{self.artist} - {self.title}"

    def __str__(self) -> str:
        return self.display_name
