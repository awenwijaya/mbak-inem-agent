import pytest
from inem.agent.wake import detect_wake, is_stop


@pytest.mark.parametrize("text", ["Mbak Inem", "mbak inem", "MBAK INEM!", "Mba Inem.", "Mbakinem", "Embak Inem",
                                  "Halo, Mbak Inem", "hei mbak inem", "Mbak Ine'm"])
def test_wake_alone(text):
    w = detect_wake(text)
    assert w.found and w.remainder == ""


@pytest.mark.parametrize("text,rest", [
    ("Mbak Inem, open Safari", "open Safari"),
    ("Mbak Inem tolong bukain Notes ya", "tolong bukain Notes ya"),
    ("Buka Safari, Mbak Inem", "Buka Safari"),
    ("Mbak Inem, jam berapa sekarang?", "jam berapa sekarang?"),
])
def test_wake_with_command(text, rest):
    w = detect_wake(text)
    assert w.found and w.remainder == rest


@pytest.mark.parametrize("text", ["Inem", "mbak tolong", "cukup inem", "Hari ini panas banget", "Bu Inem", "mbak ina",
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
