import pytest
from inem.config import load_config
from inem.llm.base import LLMBackend, LLMResult, LLMUnavailable


class FakeLLM(LLMBackend):
    """Scripted model. `replies` are returned in order (last one repeats)."""
    def __init__(self, replies=("Baik, Master.",), down=False, router=None):  # replies may be LLMResult
        self.replies, self.down, self.calls, self.router = list(replies), down, [], router

    def chat(self, messages, tools=None, max_tokens=400, temperature=0.7, response_format=None):
        self.calls.append(list(messages))
        if self.down:
            raise LLMUnavailable("tidak bisa menghubungi server model (ConnectError)")
        if self.router:
            out = self.router(messages[-1]["content"])
            if out is not None:
                return LLMResult(out)
        if max_tokens <= 4:  # intent fallback probe
            return LLMResult("OBROLAN")
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return r if isinstance(r, LLMResult) else LLMResult(r)

    def health(self):
        return not self.down


class Clock:
    def __init__(self):
        self.t = 1000.0
    def __call__(self):
        return self.t
    def advance(self, s):
        self.t += s


@pytest.fixture
def cfg(tmp_path):
    c = load_config()
    c.reminders.db_path = str(tmp_path / "reminders.db")  # never Master's real reminders
    c.reminders.notify = False
    c.ledger.db_path = str(tmp_path / "ledger.db")  # never Master's real hutang piutang
    c.code.project_roots = [str(tmp_path / "projects")]  # never Master's real projects
    c.code.data_dir = str(tmp_path / "code_jobs")
    c.obsidian.vault = str(tmp_path / "vault")  # never Master's real Obsidian vault (absent = tools off)
    c.obsidian.enabled = True  # the old Obsidian tests (Master now uses Notion: obsidian.enabled false in config.yaml)
    c.llm.auto_start = False  # tests must never launch the real 48 GB model
    c.speaker.voiceprint = "/nonexistent/inem-test/voiceprint.npz"  # never use Master's real voiceprint
    c.web_search.enabled = False  # tests never go to the internet (test_web uses a fake client)
    c.tools.apps.enabled = False  # never drive Master's real apps (test_macapps builds fakes explicitly)
    c.screen.enabled = False  # never read Master's real screen (test_screen uses a fake backend)
    c.sing.enabled = False
    c.notifications.enabled = False
    c.lyrics.enabled = False
    c.briefing.enabled = False
    c.calendar.enabled = False
    c.vision.enabled = False  # never runs `say` for songs (test_sing uses a fake voice)
    c.sing.cache_dir = str(tmp_path / "songs")
    c.spotify.enabled = False  # never control Master's real Spotify (tests build fakes explicitly)
    c.spotify.token_file = str(tmp_path / "spotify_token.json")
    c.notion.enabled = False  # never Master's real Notion (test_notion uses a fake API)
    c.notion.token_file = str(tmp_path / "notion_token.json")
    c.knowledge.enabled = False  # never index Master's real projects/Notion (test_knowledge builds its own)
    c.knowledge.db_path = str(tmp_path / "knowledge.db")
    c.knowledge.project_roots = [str(tmp_path / "projects")]
    c.self_update.root = str(tmp_path / "inem-self")  # never Inem's real code (test_selfupdate builds a fake one)
    c.self_update.state_dir = str(tmp_path / "self_update")
    return c


@pytest.fixture
def clock():
    return Clock()
