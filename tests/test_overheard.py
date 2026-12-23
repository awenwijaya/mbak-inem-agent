"""While ACTIVE the mic hears more than Master: other people, the TV, lyrics, Whisper's guesses on noise.
Speech without "Mbak Inem" only gets an answer when it is clearly meant for Inem (cases from real sessions)."""
import pytest

from inem.agent import intent, responder as R
from inem.agent.core import ACTIVE, IGNORED, STANDBY, Agent
from inem.audio.stt import Transcript, is_garbage, repeats_itself
from conftest import FakeLLM


def router(verdict):
    """The filter prompt gets `verdict`; everything else falls through to the scripted replies."""
    return lambda content: verdict if "penyaring" in content else None


def active(cfg, clock, verdict="ABAIKAN", replies=("Baik, Master.",)):
    a = Agent(cfg, FakeLLM(replies=replies, router=router(verdict)), "persona", clock=clock)
    list(a.handle("Mbak Inem", "voice"))
    assert a.mode == ACTIVE
    return a


def run(a, text, source="voice"):
    return [(r.kind, r.text) for r in a.handle(text, source)]


@pytest.mark.parametrize("t", ["Enam.", "Ahem.", "Penciptamu.", "Adalah selesku.", "Aduh lupa"])
def test_short_fragments_are_ignored_without_asking_the_model(cfg, clock, t):
    a = active(cfg, clock)
    a._last_said = "Sudah, Master."  # not a question: nothing short is expected
    out = run(a, t)
    assert [k for k, _ in out] == [IGNORED]
    assert a.llm.calls == [] and a.history == []


@pytest.mark.parametrize("t", ["You are my sleep", "Mesti abang lau salah Kak. Kamu pembaik tuku itu.",
                               "Loh kok jorok kan pake kemban dia. Udah rakyat disini kawan ya.",
                               "Bukan karena gak mau ya, karena Andi Kampus setiaan namanya terlalu baik di batas ya."])
def test_other_conversations_are_ignored_when_the_model_says_so(cfg, clock, t):
    a = active(cfg, clock, verdict="ABAIKAN")
    out = run(a, t)
    assert [k for k, _ in out] == [IGNORED]
    assert len(a.llm.calls) == 1 and a.history == []  # only the tiny filter call, no answer


def test_noise_mash_is_ignored_not_answered_with_tidak_mengerti(cfg, clock):
    a = active(cfg, clock)
    assert [k for k, _ in run(a, "asdfghjkl qwrtpsdf")] == [IGNORED]


def test_same_words_typed_still_get_an_answer(cfg, clock):
    a = active(cfg, clock, replies=["Tidak apa-apa, Master."])
    assert run(a, "Aduh lupa", source="text")[0][0] == "chat"  # typed = always meant for Inem


def test_with_wake_word_it_is_answered(cfg, clock):
    a = active(cfg, clock, replies=["Enam itu angka, Master."])
    assert run(a, "Mbak Inem, enam")[0][0] == "chat"


@pytest.mark.parametrize("t,kind", [("buka Safari", "result"), ("Siapa itu Fajar?", "chat"), ("jam berapa sekarang", "chat"),
                                    ("Terima kasih", "chat"), ("tolong catat beli susu", "result")])
def test_clear_commands_and_questions_skip_the_filter(cfg, clock, t, kind):
    a = active(cfg, clock, verdict="ABAIKAN")
    assert run(a, t)[0][0] == kind


def test_short_answer_to_her_question_is_kept(cfg, clock):
    a = active(cfg, clock, verdict="PERINTAH", replies=["Safari sudah dibuka."])
    a._last_said = "Yes, Master. Master mau Inem buka apa?"
    out = run(a, "Safari")
    assert out == [("result", f"{R.YES} Safari sudah dibuka.")]
    assert sum("penyaring" in c[-1]["content"] for c in a.llm.calls) == 1  # filter asked once, not twice


def test_model_confused_on_overheard_speech_stays_quiet(cfg, clock):
    a = active(cfg, clock, verdict="OBROLAN", replies=["[TIDAK_MENGERTI]"])
    out = run(a, "Pondernya yang membuat kamu adalah orang yang")
    assert [k for k, _ in out] == [IGNORED]


def test_ignored_speech_does_not_keep_her_active(cfg, clock):
    a = active(cfg, clock)
    for _ in range(5):  # someone keeps talking near the Mac
        clock.advance(10)
        a.keep_alive()
        run(a, "Enam.")
        a.check_timeout()
    assert a.mode == STANDBY


def test_endless_background_speech_cannot_hold_active_forever(cfg, clock):
    a = active(cfg, clock)
    for _ in range(200):  # VAD hears "speech" non-stop (TV)
        clock.advance(0.25)
        a.keep_alive()
        if a.check_timeout():
            break
    assert a.mode == STANDBY and clock.t - 1000 < a.timeout_s + 15 + 2


def test_speech_in_progress_still_delays_timeout_a_little(cfg, clock):
    a = active(cfg, clock)
    clock.advance(a.timeout_s - 1)
    a.keep_alive()  # Master is mid-sentence when the window would end
    clock.advance(1)
    assert not a.check_timeout() and a.mode == ACTIVE


def test_ignored_lyrics_keep_the_short_music_window(cfg, clock):
    a = active(cfg, clock)
    a.follow_up(10)
    clock.advance(4)
    run(a, "You are my sleep")
    clock.advance(7)
    assert a.check_timeout() and a.mode == STANDBY  # not stretched to the normal 30 s


def test_classify_overheard_without_model_stays_quiet_when_unsure():
    assert intent.classify_overheard("Adalah selesku itu loh ya kemarin", "", None) == intent.IGNORE
    assert intent.classify_overheard("buka Chrome", "", None) == intent.COMMAND


@pytest.mark.parametrize("t", ["Mbak " * 30, "ya ya ya ya ya ya ya"])
def test_whisper_loops_are_garbage(t):
    assert repeats_itself(t) and is_garbage(Transcript(t))


def test_high_compression_ratio_is_garbage():
    assert is_garbage(Transcript("Terima kasih sudah datang", compression_ratio=3.1))
    assert not is_garbage(Transcript("Mbak Inem, Mbak Inem, buka Safari", compression_ratio=1.3))
    assert not repeats_itself("Mbak Inem. Mbak Inem.")
