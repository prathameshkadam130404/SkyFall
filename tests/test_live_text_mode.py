"""Gemini Live text-modality setup, fallback cascade, media resolution, compression and plumbing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from google import genai
from google.genai import types

from skyfall_brain.__main__ import build_live_session
from skyfall_brain.config import SkyFallConfig
from skyfall_brain.providers.gemini_live import (
    DESKTOP_TOOL_NAMES,
    SYSTEM_INSTRUCTION_LIVE,
    GeminiConfigError,
    GeminiLiveSession,
    LiveResumptionState,
    LiveTextEvent,
    ResolvedModels,
    build_desktop_tools,
    media_resolution_from_name,
)


def _session(**kwargs: Any) -> GeminiLiveSession:
    return GeminiLiveSession(cast(genai.Client, object()), model_id="m1", **kwargs)


def _client(
    seen: list[tuple[str, tuple[str, ...], bool]], reject_text: set[str], *, reject_all: bool = False
) -> genai.Client:
    class Provider:
        @asynccontextmanager
        async def connect(self, *, model: str, config: types.LiveConnectConfig) -> AsyncIterator[object]:
            mods = tuple(str(m.value) for m in config.response_modalities or [])
            seen.append((model, mods, config.output_audio_transcription is not None))
            if reject_all or ("TEXT" in mods and model in reject_text):
                raise RuntimeError("1007 invalid argument: response modality")
            yield object()

    return cast(genai.Client, SimpleNamespace(aio=SimpleNamespace(live=Provider())))


def test_text_mode_setup_has_text_modality_and_no_output_transcription() -> None:
    cfg = _session(text_replies=True).build_connect_config()
    assert cfg.response_modalities == [types.Modality.TEXT]
    assert cfg.output_audio_transcription is None
    assert cfg.speech_config is None
    assert cfg.input_audio_transcription is not None


def test_audio_mode_setup_keeps_output_transcription() -> None:
    sess = _session()
    cfg = sess.build_connect_config()
    assert cfg.response_modalities == [types.Modality.AUDIO]
    assert cfg.output_audio_transcription is not None
    assert cfg.input_audio_transcription is not None
    assert sess.text_mode is False


def test_text_mode_property_reflects_request_before_connect() -> None:
    assert _session(text_replies=True).text_mode is True


def test_media_resolution_mapping() -> None:
    assert media_resolution_from_name("low") is types.MediaResolution.MEDIA_RESOLUTION_LOW
    assert media_resolution_from_name("medium") is types.MediaResolution.MEDIA_RESOLUTION_MEDIUM
    assert media_resolution_from_name("high") is types.MediaResolution.MEDIA_RESOLUTION_HIGH
    with pytest.raises(GeminiConfigError):
        media_resolution_from_name("ultra")
    assert _session(media_resolution="low").build_connect_config().media_resolution == (
        types.MediaResolution.MEDIA_RESOLUTION_LOW
    )


def test_sliding_window_trigger_and_target() -> None:
    cfg = _session(context_trigger_tokens=20_000, context_target_tokens=9_000).build_connect_config()
    comp = cfg.context_window_compression
    assert comp is not None and comp.trigger_tokens == 20_000
    assert comp.sliding_window is not None and comp.sliding_window.target_tokens == 9_000


def test_sliding_window_target_is_clamped_below_trigger() -> None:
    comp = _session(context_trigger_tokens=10_000, context_target_tokens=10_000).build_connect_config()
    assert comp.context_window_compression is not None
    window = comp.context_window_compression.sliding_window
    assert window is not None and window.target_tokens == 5_000


@pytest.mark.asyncio
async def test_text_accepted_connects_once_in_text_mode() -> None:
    seen: list[tuple[str, tuple[str, ...], bool]] = []
    async with GeminiLiveSession(_client(seen, set()), model_id="m1", text_replies=True) as sess:
        assert sess.text_mode is True
    assert seen == [("m1", ("TEXT",), False)]


@pytest.mark.asyncio
async def test_text_rejected_falls_back_to_audio_on_same_model_and_is_remembered() -> None:
    seen: list[tuple[str, tuple[str, ...], bool]] = []
    state = LiveResumptionState()
    client = _client(seen, {"m1"})
    async with GeminiLiveSession(
        client, model_id="m1", fallback_models=("m2",), text_replies=True, resumption=state
    ) as sess:
        assert sess.text_mode is False and sess.model_id == "m1"
    assert seen == [("m1", ("TEXT",), False), ("m1", ("AUDIO",), True)]
    assert state.text_rejected == {"m1"}
    seen.clear()
    async with GeminiLiveSession(client, model_id="m1", text_replies=True, resumption=state):
        pass
    assert seen == [("m1", ("AUDIO",), True)]


@pytest.mark.asyncio
async def test_fallback_cascade_tries_text_then_audio_per_model() -> None:
    seen: list[tuple[str, tuple[str, ...], bool]] = []
    calls = 0

    class Provider:
        @asynccontextmanager
        async def connect(self, *, model: str, config: types.LiveConnectConfig) -> AsyncIterator[object]:
            nonlocal calls
            calls += 1
            mods = tuple(str(m.value) for m in config.response_modalities or [])
            seen.append((model, mods, False))
            if model == "m1" or "AUDIO" in mods:
                raise RuntimeError("down")
            yield object()

    client = cast(genai.Client, SimpleNamespace(aio=SimpleNamespace(live=Provider())))
    async with GeminiLiveSession(client, model_id="m1", fallback_models=("m2",), text_replies=True) as sess:
        assert sess.model_id == "m2" and sess.text_mode is True
    assert [(m, mod) for m, mod, _ in seen] == [
        ("m1", ("TEXT",)),
        ("m1", ("AUDIO",)),
        ("m2", ("TEXT",)),
    ]


@pytest.mark.asyncio
async def test_transient_failure_does_not_mark_text_rejected() -> None:
    seen: list[tuple[str, tuple[str, ...], bool]] = []
    state = LiveResumptionState()
    with pytest.raises(RuntimeError):
        async with GeminiLiveSession(
            _client(seen, set(), reject_all=True), model_id="m1", text_replies=True, resumption=state
        ):
            pass
    assert state.text_rejected == set()


@pytest.mark.asyncio
async def test_text_rejection_does_not_poison_resumption_handle() -> None:
    seen: list[tuple[str, str | None, tuple[str, ...]]] = []

    class Provider:
        @asynccontextmanager
        async def connect(self, *, model: str, config: types.LiveConnectConfig) -> AsyncIterator[object]:
            assert config.session_resumption is not None
            mods = tuple(str(m.value) for m in config.response_modalities or [])
            seen.append((model, config.session_resumption.handle, mods))
            if "TEXT" in mods:
                raise RuntimeError("1008 policy")
            yield object()

    client = cast(genai.Client, SimpleNamespace(aio=SimpleNamespace(live=Provider())))
    state = LiveResumptionState(handle="h1", model_id="m1")
    async with GeminiLiveSession(client, model_id="m1", text_replies=True, resumption=state):
        pass
    assert seen == [("m1", "h1", ("TEXT",)), ("m1", "h1", ("AUDIO",))]
    assert state.handle == "h1"


@pytest.mark.asyncio
async def test_text_parts_stream_as_live_text_events_and_skip_thoughts() -> None:
    parts = [
        SimpleNamespace(text="Hel", thought=False, inline_data=None),
        SimpleNamespace(text="hidden", thought=True, inline_data=None),
        SimpleNamespace(text="lo", thought=None, inline_data=None),
    ]
    msgs = [
        SimpleNamespace(
            server_content=SimpleNamespace(model_turn=SimpleNamespace(parts=[p]), turn_complete=False)
        )
        for p in parts
    ]

    sess = _session(text_replies=True)

    class Fake:
        async def receive(self) -> AsyncIterator[Any]:
            for m in msgs:
                yield m
            sess._session = None  # end iter_events after one pass

    sess._session = Fake()
    events = [e async for e in sess.iter_events()]
    assert events == [LiveTextEvent(text="Hel"), LiveTextEvent(text="lo")]


def _box_prop(name: str, prop: str) -> types.Schema:
    decls = build_desktop_tools()[0].function_declarations or []
    decl = next(d for d in decls if d.name == name)
    assert decl.parameters is not None and decl.parameters.properties is not None
    assert prop in decl.parameters.properties
    assert not prop.endswith("box_2d") or prop not in (decl.parameters.required or [])
    return decl.parameters.properties[prop]


@pytest.mark.parametrize("tool", ["click", "type_text", "scroll", "point_at"])
def test_box_2d_in_target_tool_schemas(tool: str) -> None:
    schema = _box_prop(tool, "box_2d")
    assert schema.type == types.Type.ARRAY
    assert schema.items is not None and schema.items.type == types.Type.NUMBER
    assert schema.min_items == 4 and schema.max_items == 4
    assert "[ymin, xmin, ymax, xmax] 0-1000" in (schema.description or "")


def test_drag_has_from_and_to_box_2d() -> None:
    for prop in ("from_box_2d", "to_box_2d"):
        assert _box_prop("drag", prop).type == types.Type.ARRAY


def test_tool_set_unchanged_and_point_at_documents_note() -> None:
    decls = build_desktop_tools()[0].function_declarations or []
    assert tuple(d.name for d in decls) == DESKTOP_TOOL_NAMES and len(decls) == 13
    point = next(d for d in decls if d.name == "point_at")
    assert "note" in (point.description or "") and "label" in (point.description or "")
    assert "screen" in (_box_prop("point_at", "target").description or "")


def test_system_instruction_carries_new_rules() -> None:
    for needle in (
        "box_2d",
        "needs_user",
        "candidates",
        "12 words",
        "more than twice",
        "about",
        "destination=website",
    ):
        assert needle in SYSTEM_INSTRUCTION_LIVE
    assert len(SYSTEM_INSTRUCTION_LIVE) < 4000


def test_main_factory_plumbing_from_config() -> None:
    cfg = SkyFallConfig()
    cfg.models.live_media_resolution = "high"
    cfg.models.live_context_trigger_tokens = 30_000
    cfg.models.live_context_target_tokens = 15_000
    resolved = ResolvedModels(live_model="m1", fast_gate_model="g", available_bidi_models=("m1", "m2"))
    state = LiveResumptionState()
    sess = build_live_session(
        cfg, cast(genai.Client, object()), resolved, resumption=state, text_replies=True
    )
    conf = sess.build_connect_config()
    assert sess.text_mode is True and sess.resumption is state
    assert conf.media_resolution == types.MediaResolution.MEDIA_RESOLUTION_HIGH
    assert conf.context_window_compression is not None
    assert conf.context_window_compression.trigger_tokens == 30_000
    assert conf.context_window_compression.sliding_window is not None
    assert conf.context_window_compression.sliding_window.target_tokens == 15_000
    assert sess._fallback_models == ("m2",)
    audio = build_live_session(cfg, cast(genai.Client, object()), resolved, text_replies=False)
    assert audio.text_mode is False


def test_system_instruction_prefers_what_is_on_screen() -> None:
    # Visible items are clicked directly; search is the fallback, never a fixed first step.
    assert "LOOK FIRST" in SYSTEM_INSTRUCTION_LIVE
    assert "never a fixed recipe" in SYSTEM_INSTRUCTION_LIVE
    assert "search first" not in SYSTEM_INSTRUCTION_LIVE
