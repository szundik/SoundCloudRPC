from typing import Optional

from pypresence import AioPresence
from pypresence.types import ActivityType, StatusDisplayType

from models import Song


CLIENT_ID = "1529005885072867339"

# A Discord Developer Portalon feltöltött kép asset key-e.
LARGE_IMAGE_KEY = "soundcloud"


class DiscordRPC:
    def __init__(self) -> None:
        self.rpc: Optional[AioPresence] = None
        self.connected = False

    async def connect(self) -> bool:
        """
        Csatlakozik a megnyitott Discord klienshez.
        """
        if self.connected:
            return True

        try:
            self.rpc = AioPresence(CLIENT_ID)
            await self.rpc.connect()

            self.connected = True
            print("✅ Discord RPC connected!")
            return True

        except Exception as error:
            self.rpc = None
            self.connected = False
            print(f"❌ Discord RPC csatlakozási hiba: {error}")
            return False

    async def update(self, song: Song) -> bool:
        """
        Frissíti a Discord Rich Presence-t az aktuális számmal.
        """

        if not self.connected:
            connected = await self.connect()

            if not connected:
                return False

        if self.rpc is None:
            return False

        title = self._safe_text(song.title, "Unknown song")
        artist = self._safe_text(song.artist, "Unknown artist")

        if song.playing:
            state = artist
            small_text = "Playing"
        else:
            state = f"{artist} • Paused"
            small_text = "Paused"

        large_text = song.album.strip() if song.album else "SoundCloud"

        try:
            await self.rpc.update(
                activity_type=ActivityType.LISTENING,

                # Ezt látod nagyobb szövegként.
                details=title,

                # Ez lesz alatta.
                state=state,

                # Ettől elsősorban a szám címe jelenik meg
                # a Discord státuszban.
                status_display_type=StatusDisplayType.DETAILS,

                large_image=LARGE_IMAGE_KEY,
                large_text=large_text,

                small_image="playing" if song.playing else "paused",
                small_text=small_text,
            )

            print("🎮 Discord RPC frissítve.")
            return True

        except Exception as error:
            print(f"⚠️ Discord RPC frissítési hiba: {error}")

            # A kapcsolat valószínűleg megszakadt,
            # ezért a következő frissítésnél újracsatlakozunk.
            self.connected = False
            self.rpc = None
            return False

    async def clear(self) -> None:
        """
        Eltávolítja a Rich Presence-t.
        """
        if not self.connected or self.rpc is None:
            return

        try:
            await self.rpc.clear()
            print("🧹 Discord RPC törölve.")

        except Exception as error:
            print(f"⚠️ Discord RPC törlési hiba: {error}")

    @staticmethod
    def _safe_text(value: str, fallback: str) -> str:
        """
        Megakadályozza az üres vagy túl hosszú Discord-szövegeket.
        """
        text = value.strip() if value else fallback

        if len(text) < 2:
            text = text.ljust(2)

        return text[:128]


# Ezt az egy példányt fogja használni a main.py.
discord_rpc = DiscordRPC()
