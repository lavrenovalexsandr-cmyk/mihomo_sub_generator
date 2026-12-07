from __future__ import annotations

import io

from scripts.installer import console


class TTY(io.StringIO):
    def isatty(self):
        return True


def test_paint_uses_ansi_for_terminal_stream(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    stream = TTY()
    assert console.paint("prompt", console.GREEN, stream=stream) == "\x1b[32mprompt\x1b[0m"


def test_paint_leaves_non_terminal_output_unchanged():
    assert console.paint("prompt", console.GREEN, stream=io.StringIO()) == "prompt"


def test_paint_respects_no_color_environment(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    assert console.paint("prompt", console.GREEN, stream=TTY()) == "prompt"


def test_success_warning_and_error_keep_plain_text_when_not_tty(capsys):
    console.success("ready")
    console.warning("careful")
    console.error("failed")
    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["ready", "careful"]
    assert captured.err.strip() == "failed"
    assert "\\x1b[" not in captured.out + captured.err


def test_ask_colors_prompt_and_returns_input(monkeypatch):
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "answer")
    assert console.ask("Continue? ") == "answer"
    assert prompts == ["Continue? "]
