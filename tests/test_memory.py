import json
import pytest

from inem.agent.core import ACTIVE, STANDBY, Agent
from inem.agent.commands import is_confirm, match_forget, match_remember
from inem.memory.manager import MemoryManager
from inem.memory.store import MemoryStore, looks_sensitive
from conftest import FakeLLM


# ---- store ------------------------------------------------------------------
def test_store_add_search_delete_clear(tmp_path):
    st = MemoryStore(tmp_path / "m.db")
    a, created = st.add("Master alergi udang.")
    assert created and a.id == 1
    st.add("Master suka kopi hitam tanpa gula.")
    st.add("Istri Master bernama Sari.")
    assert [m.content for m in st.search("aku alergi apa ya? udang?")] == ["Master alergi udang."]
    assert st.search("kopi")[0].content.startswith("Master suka kopi")
    assert st.search("SARI")[0].id == 3
    assert st.delete([1]) == 1 and st.get(1) is None and st.search("udang") == []
    assert st.clear() == 2 and st.count() == 0


def test_store_dedupes_near_duplicates(tmp_path):
    st = MemoryStore(tmp_path / "m.db")
    st.add("Master suka kopi hitam.")
    m, created = st.add("Master suka kopi hitam")
    assert not created and st.count() == 1
    m, created = st.add("Master suka teh manis.")
    assert created and st.count() == 2


def test_store_persists_across_restarts(tmp_path):
    MemoryStore(tmp_path / "m.db").add("Master tinggal di Makassar.")
    assert MemoryStore(tmp_path / "m.db").search("makassar")[0].content == "Master tinggal di Makassar."


def test_sensitive():
    assert looks_sensitive("password wifi aku Rahasia123")
    assert looks_sensitive("PIN ATM 123456")
    assert looks_sensitive("nomor kartu 4111 1111 1111 1111")
    assert not looks_sensitive("aku alergi udang")


# ---- rules -------------------------------------------------------------------
@pytest.mark.parametrize("t,fact", [("ingat ya, aku alergi udang", "aku alergi udang"),
    ("Tolong ingat bahwa istriku namanya Sari", "istriku namanya Sari"),
    ("Remember that I hate onions", "I hate onions"), ("inget ya aku nggak minum kopi", "aku nggak minum kopi")])
def test_remember_rule(t, fact):
    assert match_remember(t) == fact


@pytest.mark.parametrize("t", ["ingatkan aku minum obat jam 9", "ingetin aku meeting", "ingat nggak kemarin kita ngobrol apa?",
                               "apa yang kamu ingat tentang aku?", "aku ingat dulu kita ke Bali"])
def test_not_remember(t):
    assert match_remember(t) is None


@pytest.mark.parametrize("t,q", [("lupakan soal udang", "udang"), ("tolong hapus ingatan tentang kopi", "kopi"),
    ("lupakan semua ingatan", "semua ingatan"), ("hapus semua ingatan", "semua ingatan"), ("forget about Sari", "Sari")])
def test_forget_rule(t, q):
    assert match_forget(t) == q


def test_confirmation_strict_by_voice():
    assert is_confirm("Ya, lanjut.", "voice") and is_confirm("iya lanjut", "voice")
    for unclear in ["ya", "lanjut", "oke", "ya deh", "yang lanjut apa?", "ya, lanjut tapi nanti"]:
        assert not is_confirm(unclear, "voice"), unclear
    assert is_confirm("ya", "text") and is_confirm("y", "text") and not is_confirm("ya tapi nanti", "text")


# ---- agent flows ---------------------------------------------------------------
def make(cfg, clock, tmp_path, router=None, replies=("Baik, Master.",)):
    llm = FakeLLM(replies=replies, router=router)
    mm = MemoryManager(cfg, llm, store=MemoryStore(tmp_path / "m.db"))
    a = Agent(cfg, llm, "persona", clock=clock, memory=mm)
    a.mode = ACTIVE
    return a, mm


def run(a, text, source="text"):
    return [(r.kind, r.text) for r in a.handle(text, source)]


def normalizer(content):
    if content.startswith("Ubah kalimat"):
        return "Master alergi udang."
    return None


def test_remember_command(cfg, clock, tmp_path):
    a, mm = make(cfg, clock, tmp_path, router=normalizer)
    out = run(a, "ingat ya, aku alergi udang")
    assert out == [("ack", "Yes, Master."), ("result", "Sudah Inem ingat: Master alergi udang.")]
    assert mm.store.count() == 1
    assert run(a, "ingat ya, aku alergi udang")[1] == ("result", "Inem sudah ingat itu kok: Master alergi udang.")
    assert "Master alergi udang." in a.build_messages("masak apa ya", False)[0]["content"]


def test_remember_refuses_secrets(cfg, clock, tmp_path):
    a, mm = make(cfg, clock, tmp_path)
    out = run(a, "ingat ya, password wifi rumah Rahasia123")
    assert out[0] == ("ack", "Yes, Master.") and out[1][1].startswith("Maaf, Inem belum bisa melakukan itu karena")
    assert mm.store.count() == 0


def test_forget_needs_clear_voice_confirmation(cfg, clock, tmp_path):
    a, mm = make(cfg, clock, tmp_path)
    mm.store.add("Master alergi udang.")
    out = run(a, "lupakan soal udang", "voice")
    assert out[0] == ("ack", "Yes, Master.") and out[1][0] == "confirm" and "terhapus permanen, lanjut?" in out[1][1]
    clock.advance(300)
    assert not a.check_timeout() and a.mode == ACTIVE  # waiting for confirmation doesn't count
    assert run(a, "ya", "voice") == [("cancel", "Nggih, Master. Inem batalkan, tidak ada yang diubah.")]
    assert mm.store.count() == 1  # unclear answer -> nothing deleted
    run(a, "lupakan soal udang", "voice")
    out = run(a, "Ya, lanjut.", "voice")
    assert out[0][0] == "result" and "1 ingatan" in out[0][1] and "Master" in out[0][1]
    assert mm.store.count() == 0


def test_forget_all_and_not_found(cfg, clock, tmp_path):
    a, mm = make(cfg, clock, tmp_path)
    assert run(a, "lupakan soal udang")[1][1].startswith("Maaf, Inem belum bisa melakukan itu karena")
    mm.store.add("Master suka kopi.")
    mm.store.add("Master tinggal di Makassar.")
    assert "Semua 2 ingatan" in run(a, "hapus semua ingatan")[1][1]
    run(a, "ya, lanjut")
    assert mm.store.count() == 0


def test_stop_phrase_cancels_pending(cfg, clock, tmp_path):
    a, mm = make(cfg, clock, tmp_path)
    mm.store.add("Master suka kopi.")
    run(a, "lupakan soal kopi")
    assert run(a, "cukup, Inem")[0][0] == "standby" and a.mode == STANDBY and a.pending is None
    assert mm.store.count() == 1


def test_auto_extract_after_chat(cfg, clock, tmp_path):
    def router(content):
        if content.startswith("Tugasmu"):
            return json.dumps({"facts": ["Master punya kucing bernama Mochi."]})
        return None
    a, mm = make(cfg, clock, tmp_path, router=router, replies=["Wah lucu sekali, Master!"])
    run(a, "aku punya kucing namanya Mochi")
    new = a.post_turn()
    assert [m.content for m in new] == ["Master punya kucing bernama Mochi."]
    assert a.post_turn() == []  # only once per exchange
    run(a, "apa kabar?")  # nothing personal -> no extraction call
    n = len(a.llm.calls)
    a.post_turn()
    assert len(a.llm.calls) == n


def test_many_memories_use_search(cfg, clock, tmp_path):
    a, mm = make(cfg, clock, tmp_path)
    for i in range(60):
        mm.store.add(f"Master punya catatan nomor {i} tentang topik{i}.")
    mm.store.add("Master alergi udang.")
    msgs = a.build_messages("boleh makan udang nggak ya?", False)
    assert "alergi udang" in msgs[-1]["content"] or "alergi udang" in msgs[0]["content"]
    assert msgs[0]["content"].count("- Master") <= mm.max_in_prompt


# ---- regressions found in the Stage 2 end-to-end run ------------------------------
def test_telling_about_yourself_is_chat_not_command():
    from inem.agent.intent import CHAT, COMMAND, classify_rules
    assert classify_rules("istriku namanya Sari, ulang tahunnya tanggal 3 Maret") == CHAT
    assert classify_rules("aku punya kucing namanya Mochi") == CHAT
    assert classify_rules("my wife is called Sari") == CHAT
    assert classify_rules("aku mau kamu buka Safari") == COMMAND


def test_dedupe_rewording_and_subset(tmp_path):
    st = MemoryStore(tmp_path / "m.db")
    st.add("Master punya kucing bernama Mochi yang suka tidur di sofa.")
    _, created = st.add("Master memiliki kucing bernama Mochi.")
    assert not created and st.count() == 1
    _, created = st.add("Master suka teh hitam.")
    _, created2 = st.add("Master suka kopi hitam.")
    assert created and created2


def test_forget_also_scrubs_session_history(cfg, clock, tmp_path):
    a, mm = make(cfg, clock, tmp_path, replies=["Lucu sekali, Master.", "Cuacanya cerah, Master."])
    mm.store.add("Master punya kucing bernama Mochi.")
    run(a, "aku punya kucing namanya Mochi")
    run(a, "cuaca hari ini gimana?")
    run(a, "lupakan soal kucing")
    run(a, "ya, lanjut")
    assert not any("Mochi" in m["content"] for m in a.history)
    assert any("cuaca" in m["content"] for m in a.history)


def test_extraction_runs_after_command_turns_too(cfg, clock, tmp_path):
    seen = []
    def router(content):
        if content.startswith("Tugasmu"):
            seen.append(content)
            return json.dumps({"facts": []})
        return None
    a, mm = make(cfg, clock, tmp_path, router=router)
    run(a, "bikinin pantun buat istriku Sari yang ulang tahun 3 Maret")
    a.post_turn()
    assert seen and "Ucapan Master: bikinin pantun" in seen[0]


def test_personal_prefilter_handles_possessive_suffix():
    from inem.memory.manager import _PERSONAL
    for t in ["istriku namanya Sari", "anaknya Master sekolah di SD 3", "mobilku warna merah", "my birthday is May 2"]:
        assert _PERSONAL.search(t), t
    assert not _PERSONAL.search("siapa presiden pertama Indonesia?")


def test_false_save_claim_is_corrected(cfg, clock, tmp_path):
    from inem.agent.responder import claims_saved, SAVE_CORRECTION
    assert claims_saved("Baik, Master. Inem sudah catat ya.") and claims_saved("Nanti Inem simpan, Master")
    assert not claims_saved("Inem ingat Master alergi udang.")
    a, mm = make(cfg, clock, tmp_path, replies=["Siap, sudah Inem catat, Master."],
                 router=lambda c: json.dumps({"facts": []}) if c.startswith("Tugasmu") else None)
    run(a, "aku suka nonton bola")
    a.post_turn()
    assert a.correction == SAVE_CORRECTION
    # a true claim (fact really stored) gets no correction
    a, mm = make(cfg, clock, tmp_path, replies=["Siap, sudah Inem catat, Master."],
                 router=lambda c: json.dumps({"facts": ["Master suka nonton bola."]}) if c.startswith("Tugasmu") else None)
    run(a, "aku suka nonton bola")
    a.post_turn()
    assert a.correction is None and mm.store.count() == 1
