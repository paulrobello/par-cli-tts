"""Offline HTTP contract coverage for Gemini speech generation."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import wave
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from typer.testing import CliRunner

from par_tts.cli.tts_cli import app
from par_tts.providers.gemini import GeminiProvider
from par_tts.providers.registry import get_builtin_provider_plugins
from par_tts.voice_packs import get_voice_pack

_PCM = b"\x00\x00\x01\x00"


def _wav() -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24_000)
        wav.writeframes(_PCM)
    return stream.getvalue()


@pytest.mark.parametrize("model", [None, "gemini-3.8-flash-tts"])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_interactions_sends_stateless_speech_and_preserves_wav(model: str | None, asynchronous: bool) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta/interactions"
        assert request.headers["x-goog-api-key"] == "test-key"
        assert json.loads(request.content) == {
            "model": model or "gemini-3.8-flash-lite-tts",
            "input": [{"type": "user_input", "content": [{"type": "text", "text": "Hello"}]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": "Kore"}]},
            "store": False,
        }
        return httpx.Response(
            200,
            json={
                "steps": [
                    {"type": "user_input", "content": [{"type": "text", "text": "Hello"}]},
                    {
                        "type": "model_output",
                        "content": [
                            {"type": "audio", "data": base64.b64encode(_wav()).decode()},
                            {"type": "text", "text": "Ignored"},
                        ],
                    },
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with patch("par_tts.providers.gemini.create_http_client", return_value=client):
            provider = GeminiProvider("test-key")
            if asynchronous:
                assert asyncio.run(provider.generate_speech_async("Hello", "kore", model=model)) == _wav()
            else:
                assert provider.generate_speech("Hello", "kore", model=model) == _wav()


def test_explicit_preview_model_still_uses_generate_content() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta/models/gemini-2.5-flash-preview-tts:generateContent"
        payload = json.loads(request.content)
        assert payload["generationConfig"]["responseModalities"] == ["AUDIO"]
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"inlineData": {"data": base64.b64encode(_PCM).decode()}},
                            ]
                        }
                    }
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with patch("par_tts.providers.gemini.create_http_client", return_value=client):
            assert (
                GeminiProvider("test-key").generate_speech("Hello", "Kore", model="gemini-2.5-flash-preview-tts")
                == _wav()
            )


def test_interactions_missing_audio_is_a_clear_error() -> None:
    response = httpx.Response(200, json={"steps": [{"type": "model_output", "content": []}]})
    with httpx.Client(transport=httpx.MockTransport(lambda _: response)) as client:
        with patch("par_tts.providers.gemini.create_http_client", return_value=client):
            with pytest.raises(RuntimeError, match="did not return WAV audio"):
                GeminiProvider("test-key").generate_speech("Hello", "Kore")


def test_cli_default_generates_wav(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("par_tts.cli.config_file.platformdirs.user_config_dir", lambda _: str(tmp_path))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    out = tmp_path / "gemini.wav"

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta/interactions"
        assert json.loads(request.content)["model"] == "gemini-3.8-flash-lite-tts"
        return httpx.Response(
            200,
            json={
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {"type": "audio", "data": base64.b64encode(_wav()).decode()},
                        ],
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with patch("par_tts.providers.gemini.create_http_client", return_value=client):
            result = CliRunner().invoke(app, ["Hello", "-P", "gemini", "--output", str(out), "--no-play"])
    assert result.exit_code == 0, result.output
    assert out.read_bytes() == _wav()


def test_storytelling_voice_pack_and_provider_registry_use_gemini_38() -> None:
    pack = get_voice_pack("storytelling")
    model = next(entry.model for entry in pack.recommendations if entry.provider == "gemini")
    assert model == get_builtin_provider_plugins()["gemini"].default_model == "gemini-3.8-flash-lite-tts"
