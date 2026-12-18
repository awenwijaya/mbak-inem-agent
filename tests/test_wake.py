import pytest
from inem.agent.wake import detect_wake, is_stop


@pytest.mark.parametrize("text", ["Mbak Inem", "mbak inem", "MBAK INEM!", "Mba Inem.", "Mbakinem", "Embak Inem",
                                  "Halo, Mbak Inem", "hei mbak inem", "Mbak Ine'm", "Inem", "Inem!", "halo Inem",
                                  "Bu Inem", "Mbak Inem. Mbak Inem.", "Mbak Inem, Mbak Inem, Mbak Inem",
                                  "Inem, Inem", "halo Mbak Inem, hai Inem"])
def test_wake_alone(text):
    w = detect_wake(text)
    assert w.found and w.remainder == ""


@pytest.mark.parametrize("text,rest", [
    ("Mbak Inem, open Safari", "open Safari"),
    ("Mbak Inem tolong bukain Notes ya", "tolong bukain Notes ya"),
    ("Buka Safari, Mbak Inem", "Buka Safari"),
    ("Mbak Inem, jam berapa sekarang?", "jam berapa sekarang?"),
    ("Mbak Inem buka Google Chrome", "buka Google Chrome"),
    ("Inem buka Google Chrome", "buka Google Chrome"),
    ("Inem, tolong buka Safari.", "tolong buka Safari."),
    ("Halo Inem, jam berapa?", "jam berapa?"),
    ("buka Google Chrome, Inem", "buka Google Chrome"),
    ("Inem, gulanya sudah cukup belum?", "gulanya sudah cukup belum?"),
    # called twice (loud music hid the first call): the extra call is not part of the request
    ("Mbak Inem. Mbak Inem, putar lagu Kangen", "putar lagu Kangen"),
    ("Inem, Inem, buka Chrome", "buka Chrome"),
    ("Mbak Inem, buka Chrome, Inem", "buka Chrome"),
    ("Mbak Inem, telepon Pak Pinem", "telepon Pak Pinem"),
    ("Mbak Inem, buka file mbak-inem.txt", "buka file mbak-inem.txt"),
])
def test_wake_with_command(text, rest):
    w = detect_wake(text)
    assert w.found and w.remainder == rest


@pytest.mark.parametrize("text", ["mbak tolong", "cukup inem", "Cukup, Mbak Inem", "Hari ini panas banget", "mbak ina",
                                  "tadi Inem bilang apa ya", "kemarin inem masak apa", "enem", "pinem", "Inemnya mana",
                                  "buka ~/Documents/inem", "file inem.txt",
                                  "ada file apa di ~/Documents/Projects/mbak-inem/scripts?", "buka mbak-inem.txt",
                                  "cek folder mbak_inem", "/Users/awen/mbakinem"])
def test_not_wake(text):
    assert not detect_wake(text).found


@pytest.mark.parametrize("text", ["cukup, Inem", "Cukup Inem.", "cukup inem terima kasih", "udah cukup, Inem",
                                  "Cukup, Mbak Inem"])
def test_stop(text):
    assert is_stop(text)


@pytest.mark.parametrize("text", ["cukup", "Inem, gulanya sudah cukup belum?", "cukupkan saldo inem ke rekening saya ya mbak"])
def test_not_stop(text):
    assert not is_stop(text)
