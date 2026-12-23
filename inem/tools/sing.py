"""sing_song: Inem sings with her own voice (inem/audio/sing.py). The song is made here; the agent plays it after
her answer."""
from __future__ import annotations

from ..audio.sing import SONGS, Singer, compose, find_song, known_song, repertoire
from .base import Tool, params, s


def make_sing_tools(singer: Singer) -> list[Tool]:
    def v(a):
        if not (str(a.get("song") or "").strip() or str(a.get("lyrics") or "").strip()):
            raise ValueError("sebut lagu yang Inem hafal (song) atau tulis liriknya (lyrics)")
        if len(str(a.get("lyrics") or "")) > 700:
            raise ValueError("liriknya terlalu panjang (maks 8 baris pendek)")

    def run(a):
        lyrics = str(a.get("lyrics") or "").strip()
        if lyrics:
            return singer.make(compose(str(a.get("title") or "Lagu Inem").strip(), lyrics))
        key = find_song(str(a.get("song") or ""))
        if key is None:
            return (f"ERROR: Inem belum hafal lagu '{a.get('song')}'. Yang Inem hafal: {repertoire()}. Lagu orang lain "
                    "tidak Inem nyanyikan (hak cipta): tawarkan memutarnya di Spotify, atau Inem buat lagu sendiri "
                    "tentang itu (isi lyrics)")
        return singer.make(known_song(key, str(a.get("name") or "").strip()))

    return [Tool(
        "sing_song",
        "Bernyanyi dengan suara Inem. Lagu yang Inem hafal: " + repertoire() + " (lagu ulang tahun bisa dengan "
        "nama: isi name). Untuk 'nyanyikan lagu tentang X', tulis lirik ASLI buatanmu sendiri di lyrics: 2-8 baris "
        "pendek bahasa Indonesia sederhana, tiap baris 6-12 suku kata, pisahkan baris dengan baris baru. JANGAN "
        "menulis lirik lagu orang lain/lagu terkenal (berhak cipta): untuk itu tawarkan memutarnya di Spotify. "
        "Setelah tool ini, jawab singkat saja (mis. 'Ini lagunya, Master'); lagunya diputar sesudah jawabanmu.",
        params(song=s("judul lagu yang Inem hafal"), lyrics=s("lirik lagu buatan Inem sendiri (baris-baris)"),
               title=s("judul lagu buatan Inem"), name=s("nama untuk lagu ulang tahun")),
        run, validate=v)]
