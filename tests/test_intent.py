import pytest
from inem.agent.intent import COMMAND, CHAT, classify, classify_rules


@pytest.mark.parametrize("t", ["open Safari", "buka Safari", "tolong bukain Notes ya", "Bikin reminder meeting jam 3",
    "ingetin aku minum obat jam 8", "cariin file laporan keuangan", "please translate this to English",
    "bisa tolong buatkan puisi?", "Can you open Mail?", "hapus file test.txt", "kasih tips hemat listrik dong",
    "jelasin fotosintesis", "Coba hitung 17 kali 23"])
def test_commands(t):
    assert classify_rules(t) == COMMAND


@pytest.mark.parametrize("t", ["Apa kabar?", "siapa presiden pertama Indonesia?", "jam berapa sekarang?",
    "Halo Inem", "terima kasih ya", "What's the weather like in Jogja?", "Kenapa langit biru?",
    "gimana caranya masak rendang?", "selamat pagi"])
def test_chat(t):
    assert classify_rules(t) == CHAT


def test_ambiguous_uses_llm_then_defaults_to_chat():
    assert classify_rules("lagi capek nih") is None
    assert classify("lagi capek nih", llm=None) == CHAT
