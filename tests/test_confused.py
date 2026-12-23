"""Odd / nonsensical requests always get the same fixed answer."""
import pytest

from inem.agent import intent, responder as R
from inem.agent.core import ACTIVE, Agent
from conftest import FakeLLM

FIXED = "Maaf Master, Inem tidak mengerti maksud Master apa."


def run(a, text, source="text"):
    return [(r.kind, r.text) for r in a.handle(text, source)]


def agent(cfg, llm):
    a = Agent(cfg, llm, "persona")
    a.mode = ACTIVE
    return a


@pytest.mark.parametrize("t", ["asdfghjkl", "???", "...!!", "qwrtpsdf zxcvbnm", "aaaaaaaa", "hjkl hjklmnbv"])
def test_keyboard_mash_detected(t):
    assert R.looks_nonsense(t)


@pytest.mark.parametrize("t", ["buka Safari", "12", "ingatkan aku jam 12 untuk makan siang", "strengths and weaknesses",
                               "cek https://github.com/xyz", "wkwkwk lucu banget", "apa kabar?", "laporan_2026.xlsx",
                               "Inem, rangkum file ini", "ok"])
def test_normal_text_not_flagged(t):
    assert not R.looks_nonsense(t)


def test_model_tag_and_plain_confusion_become_fixed_wording():
    assert R.finalize_chat("[TIDAK_MENGERTI]") == FIXED
    assert R.finalize_command("[tidak mengerti]") == FIXED
    assert R.finalize_chat("Maaf, Master, Inem tidak paham maksudnya.") == FIXED
    # a real clarifying question is kept: it helps Master more than the fixed sentence
    q = "Maaf, Inem kurang paham. Maksud Master file laporan yang mana?"
    assert R.finalize_chat(q) != FIXED


def test_mash_answered_in_code_without_model_or_yes_master(cfg):
    llm = FakeLLM(["tidak dipakai"])
    a = agent(cfg, llm)
    assert run(a, "asdfghjkl qwrtpz") == [("chat", FIXED)]
    assert llm.calls == [] and a.history[-1]["content"] == FIXED


def test_intent_model_says_odd(cfg):
    llm = FakeLLM(["tidak dipakai"], router=lambda m: "ANEH" if m.startswith("Klasifikasikan") else None)
    a = agent(cfg, llm)
    assert run(a, "kursi biru melompat ke dalam angka tujuh") == [("chat", FIXED)]
    assert intent.classify("kursi biru melompat ke dalam angka tujuh", llm) == intent.NONSENSE


def test_command_the_model_cannot_understand(cfg):
    a = agent(cfg, FakeLLM(["[TIDAK_MENGERTI]"]))
    out = run(a, "buka jendela waktu di dalam kopi")
    assert out == [("result", FIXED)]  # never "Yes, Master." followed by "Inem tidak mengerti"


def test_wake_word_plus_mash(cfg):
    a = Agent(cfg, FakeLLM(), "persona")
    assert run(a, "Inem, sdfghjkl", "voice") == [("chat", FIXED)]
