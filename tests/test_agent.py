from inem.agent.core import ACTIVE, STANDBY, Agent
from inem.agent import responder as R
from conftest import FakeLLM


def run(agent, text):
    return [(r.kind, r.text) for r in agent.handle(text)]


def make(cfg, clock, **kw):
    return Agent(cfg, FakeLLM(**kw), "persona", clock=clock)


def test_standby_ignores_everything_but_wake(cfg, clock):
    a = make(cfg, clock)
    assert run(a, "buka Safari") == [] and a.mode == STANDBY
    assert run(a, "apa kabar?") == [] and a.llm.calls == []
    assert run(a, "Mbak Inem") == [("wake", R.WAKE_ACK)] and a.mode == ACTIVE


def test_wake_plus_command_runs_immediately_with_single_yes(cfg, clock):
    a = make(cfg, clock, replies=["Yes, Master. Safari sudah Inem buka."])
    out = run(a, "Mbak Inem, open Safari")
    assert out == [("result", "Yes, Master. Safari sudah Inem buka.")]  # no tool used: one reply, one "Yes, Master." 
    assert a.history[-1]["content"] == "Yes, Master. Safari sudah Inem buka."


def test_no_yes_before_the_model_understood_the_command(cfg, clock):
    # "Yes, Master." first and then "Maaf, Inem tidak mengerti" sounded like two answers: the model goes first
    a = make(cfg, clock, replies=["Selesai."])
    a.mode = ACTIVE
    g = a.handle("buka Notes")
    r = next(g)
    assert (r.kind, r.text) == ("result", "Yes, Master. Selesai.") and len(a.llm.calls) == 1
    a.llm.replies = [R.CONFUSED_TAG]
    assert run(a, "buka jendela waktu di dalam kopi") == [("result", R.CONFUSED)]


def test_model_still_loading_is_said_first(cfg, clock):
    a = make(cfg, clock, replies=["Selesai."])
    a.mode = ACTIVE
    a.model_ready = lambda: False
    assert run(a, "buka Notes") == [("ack", R.MODEL_WAIT), ("result", "Yes, Master. Selesai.")]
    assert run(a, "apa kabar?")[0] == ("ack", R.MODEL_WAIT)
    a.model_ready = lambda: True
    assert run(a, "apa kabar?")[0][0] == "chat"


def test_question_gets_address_not_yes(cfg, clock):
    a = make(cfg, clock, replies=["Ibu kotanya Jakarta."])
    a.mode = ACTIVE
    out = run(a, "apa ibu kota Indonesia?")
    assert out == [("chat", "Master, ibu kotanya Jakarta.")] or out == [("chat", "Master, Ibu kotanya Jakarta.")]
    assert "yes, master" not in out[0][1].lower()


def test_followups_without_wake_then_timeout(cfg, clock):
    a = make(cfg, clock)
    run(a, "Mbak Inem")
    clock.advance(20)
    assert run(a, "buka Safari")[0][1].startswith("Yes, Master.")
    clock.advance(29)
    assert not a.check_timeout() and a.mode == ACTIVE
    clock.advance(2)
    assert a.check_timeout() and a.mode == STANDBY
    assert run(a, "buka Safari") == []


def test_timeout_paused_while_busy(cfg, clock):
    a = make(cfg, clock)
    run(a, "Mbak Inem")
    a.set_busy(True)  # speaking / working / waiting for confirmation
    clock.advance(120)
    assert not a.check_timeout()
    a.set_busy(False)
    clock.advance(29)
    assert not a.check_timeout()
    clock.advance(1)
    assert a.check_timeout()


def test_stop_phrase(cfg, clock):
    a = make(cfg, clock)
    run(a, "Mbak Inem")
    assert run(a, "cukup, Inem") == [("standby", R.STANDBY_ACK)] and a.mode == STANDBY
    assert run(a, "cukup, Inem") == []  # ignored in standby


def test_model_server_down(cfg, clock):
    a = make(cfg, clock, down=True)
    out = run(a, "Mbak Inem, buka Safari")
    assert len(out) == 1  # no "Yes, Master." in front of "Maaf, Inem belum bisa"
    assert out[0][0] == "result" and out[0][1].startswith("Maaf, Inem belum bisa melakukan itu karena")
    chat = run(a, "apa kabar?")
    assert chat[0][0] == "chat" and "Master" in chat[0][1]


def test_long_conversation_stays_consistent(cfg, clock):
    replies = ["Yes, Master. Sudah.", "Cuacanya cerah.", "YES MASTER! Beres.", "Halo Master!", "Oke."] * 12
    a = make(cfg, clock, replies=replies)
    run(a, "Mbak Inem")
    inputs = ["buka Safari", "bagaimana cuaca hari ini?", "bikin catatan belanja", "halo", "tutup Mail"] * 12
    for t in inputs:
        clock.advance(5)
        out = run(a, t)
        texts = " ".join(x[1] for x in out)
        assert texts.lower().count("yes, master") + texts.lower().count("yes master") == (1 if out[-1][0] == "result" else 0)
        assert "Master" in texts
        assert a.mode == ACTIVE
    assert len(a.history) <= 2 * a.max_turns
    assert a.build_messages("x", False)[0]["role"] == "system"  # persona always first


# ---- short follow-up window after a music command --------------------------------------------------------
def test_follow_up_window_is_short_then_normal_again(cfg, clock):
    a = make(cfg, clock)
    a.mode = ACTIVE
    a.follow_up(10)
    clock.advance(9.9)
    assert not a.check_timeout()
    clock.advance(0.2)
    assert a.check_timeout() and a.mode == STANDBY
    a.mode = ACTIVE
    a.touch()
    clock.advance(20)
    assert not a.check_timeout()  # the normal 30 s window again


def test_speech_heard_at_the_end_of_the_window_is_not_cut_off(cfg, clock):
    a = make(cfg, clock)
    a.mode = ACTIVE
    a.follow_up(10)
    clock.advance(9)
    a.keep_alive()  # Master starts talking just before the window ends
    clock.advance(1.4)
    assert not a.check_timeout()
    clock.advance(0.2)
    assert a.check_timeout()


def test_music_heard_as_speech_cannot_keep_her_active_forever(cfg, clock):
    a = make(cfg, clock)
    a.mode = ACTIVE
    a.follow_up(10)
    for i in range(200):  # the song sounds like speech to the VAD, every 0.25 s
        clock.advance(0.25)
        a.keep_alive()
        if a.check_timeout():
            break
    assert a.mode == STANDBY and i * 0.25 <= 10 + 6 + 1.5


def test_new_input_ends_the_short_window(cfg, clock):
    a = make(cfg, clock, replies=["Ibu kotanya Jakarta, Master."])
    a.mode = ACTIVE
    a.follow_up(10)
    list(a.handle("apa ibu kota Indonesia?"))
    clock.advance(15)
    assert not a.check_timeout()
