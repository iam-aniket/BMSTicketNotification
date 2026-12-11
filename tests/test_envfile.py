import os

from monitor.envfile import load_env_file


def test_env_file_parsing_and_environment_precedence(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text("# comment\nTELEGRAM_BOT_TOKEN='1:abc'\n\nTELEGRAM_CHAT_ID=42\nJUNK\n")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "99")
    vals = load_env_file(p, apply=True)
    assert vals["TELEGRAM_BOT_TOKEN"] == "1:abc"
    assert vals["TELEGRAM_CHAT_ID"] == "99"          # real environment wins over .env
    assert os.environ["TELEGRAM_BOT_TOKEN"] == "1:abc"
    assert os.environ["TELEGRAM_CHAT_ID"] == "99"
