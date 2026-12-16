from inem.agent import responder as R


def test_strip_yes_once_and_repeated():
    assert R.strip_yes("Yes, Master. Safari sudah dibuka.") == "Safari sudah dibuka."
    assert R.strip_yes("Yes Master! Yes, Master. Siap.") == "Siap."
    assert R.strip_yes("yes, your highness. Done") == "Done"


def test_full_command_has_exactly_one_yes():
    for body in ["Yes, Master. Sudah.", "Sudah.", "", "YES, MASTER! yes master. ok"]:
        full = R.full_command_text(body)
        assert full.startswith("Yes, Master.")
        assert full.lower().count("yes, master") + full.lower().count("yes master") == 1


def test_failure_template():
    assert R.failure("tool-nya belum dipasang.") == "Maaf, Inem belum bisa melakukan itu karena tool-nya belum dipasang."


def test_chat_always_addresses_master():
    assert R.finalize_chat("Iya, cuacanya cerah.") == "Master, iya, cuacanya cerah."
    assert R.finalize_chat("Jakarta itu ibu kota.") == "Master, Jakarta itu ibu kota."
    assert R.finalize_chat("Halo Master!") == "Halo Master!"
    assert R.finalize_chat("Of course, Your Highness.") == "Of course, Your Highness."
    assert R.has_address(R.finalize_chat("Yes, Master. Halo"))


def test_failure_wording_is_normalized():
    body = "Maaf, Inem tidak bisa membaca file kunci privat seperti id_ed25519 karena file itu berisi rahasia. Pakai Terminal."
    assert R.finalize_command(body) == "Maaf, Inem belum bisa melakukan itu karena file itu berisi rahasia. Pakai Terminal."
    assert R.finalize_command("Maaf, Master, saya nggak bisa buka itu karena aplikasinya tidak ada.") == \
        "Maaf, Inem belum bisa melakukan itu karena aplikasinya tidak ada."
    ok = "Maaf, Inem belum bisa melakukan itu karena X."
    assert R.finalize_command(ok) == ok
    assert R.finalize_command("Maaf menunggu, sudah selesai.") == "Maaf menunggu, sudah selesai."


def test_name_inem_keeps_capital():
    assert R.ensure_address("Inem akan menjalankan perintah shell: df -h.").startswith("Master, Inem akan")


def test_address_prefix_lowercases_common_starters():
    from inem.agent.responder import ensure_address
    assert ensure_address("Ada 6 file di sana.") == "Master, ada 6 file di sana."
    assert ensure_address("Jakarta sedang hujan.") == "Master, Jakarta sedang hujan."
