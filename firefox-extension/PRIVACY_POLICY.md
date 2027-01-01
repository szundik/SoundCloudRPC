# SoundCloud RPC Bridge – Adatkezelési tájékoztató

Hatályos: 2026. november 7.

## 1. Az addon célja

A SoundCloud RPC Bridge Firefox-kiegészítő a SoundCloud aktuálisan lejátszott számának adatait továbbítja a felhasználó saját számítógépén futó SoundCloud RPC Bridge Python alkalmazásnak. Az alkalmazás ezekből Windows-értesítést, Discord Rich Presence-t és dalszöveg-megjelenítést készít.

## 2. Milyen adatokat olvas az addon?

Az addon kizárólag az aktuális SoundCloud-lejátszáshoz szükséges adatokat olvassa:

- a szám címe;
- az előadóként megjelenő név;
- a lejátszás vagy szüneteltetés állapota;
- az aktuális lejátszási pozíció és a szám hossza;
- a SoundCloud által megjelenített borítókép címe;
- az aktuális SoundCloud-oldal URL-je.
- ha a böngésző engedi, a lejátszott hang pillanatnyi, összesített frekvenciasáv-szintjei a vizualizációhoz;
- a hangszintmérő rövid technikai állapota a hiba megállapításához.

Az addon nem olvas jelszavakat, üzeneteket, könyvjelzőket, űrlapadatokat vagy más weboldalak tartalmát.

## 3. Hová kerülnek az adatok?

Az adatokat az addon kizárólag a felhasználó saját számítógépén futó helyi alkalmazásnak küldi erre a címre:

`http://127.0.0.1:8765/now-playing`

Az addon nem küldi ezeket az adatokat a fejlesztőnek, reklámhálózatnak, elemzőszolgáltatásnak vagy más távoli szervernek.

A hangszintmérő kizárólag az aktuális SoundCloud-lejátszó elemének adataiból számít 12 összesített szintet. Nem használ mikrofont, nem készít hangfelvételt és nem továbbít hangmintákat; csak a szinteket és egy rövid állapotjelzést küld a helyi alkalmazásnak. Védett tartalom vagy böngészős korlátozás esetén nem feltétlenül érhető el.

## 4. Tárolás és megőrzés

Az addon önállóan nem tárol lejátszási előzményeket és nem hoz létre felhasználói profilt. A helyi Python alkalmazás az aktuális szám adatait csak a működéshez szükséges ideig, memóriában tartja. A lejátszás megszűnése után az adatok elévülnek és nem készül belőlük előzmény.

## 5. Külső szolgáltatások

Az addon nem használ külső szolgáltatást. A külön futó Python alkalmazás számváltáskor automatikusan kereshet dalszöveget az LRCLIB szolgáltatásnál, és ehhez a szám címét és előadóját továbbítja. A megjelenítéshez a borítót is letöltheti a kép címéről, a Discord-státuszhoz pedig a szám adatait a Discord-kliensnek továbbítja. A megtalált dalszövegeket és borítókat az alkalmazás helyben gyorsítótárazhatja. Ezek az alkalmazás funkciói; az addon maga nem küldi az adatokat az LRCLIB-nek vagy a Discordnak.

## 6. Jogosultságok

Az addon SoundCloud-oldalakon futó tartalom-szkriptet használ, és a helyi bridge eléréséhez szükséges hálózati jogosultsággal rendelkezik. A `websiteContent` adatkezelési kategória azért szerepel a Firefox manifestben, mert az addon a SoundCloud-oldalon látható aktuális lejátszási adatokat olvassa ki.

## 7. Kapcsolat és változások

Ez egy helyben futó, személyes használatra készült projekt. Az adatkezelési tájékoztató csak a projekt működésének lényeges változásakor módosul.
