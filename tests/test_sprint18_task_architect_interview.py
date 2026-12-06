from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omni_agent.remote.task_refiner import (
    compile_task_from_interview,
    format_interview_html,
    format_passport_preview_html,
    generate_clarifying_interview,
)
from omni_agent.remote.telegram_bot_daemon import TelegramRelayDaemon


@pytest.mark.asyncio
async def test_architect_interview_uses_ollama_thinking_and_unloads_e2b(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OMNI_LOCAL_VERIFIER_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("OMNI_VISION_MODEL", "gemma4:e4b")
    monkeypatch.setenv("OMNI_JEV_MODEL", "gemma4:e2b")

    seen_requests: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append((request.url.path, body))
        if request.url.path.endswith("/api/generate"):
            return httpx.Response(200, json={"done": True})
        if request.url.path.endswith("/api/chat"):
            return httpx.Response(
                200,
                json={
                    "message": {
                        "thinking": "Analyzing drum machine / MIDI controller for AI sampling $50-$150...",
                        "content": json.dumps(
                            {
                                "understood_goal_uk": "Компактний MIDI-контролер або драм-машина для семплів і роботи з ШІ ($50–150).",
                                "detected_category": "midi_synth_controller",
                                "preliminary_models": ["Akai MPK Mini Mk3", "Arturia MiniLab 3", "M-VAVE SMK-25 II"],
                                "questions": [
                                    {
                                        "id": 1,
                                        "question_uk": "Автономний інструмент чи MIDI-контролер до ПК/ноутбука?",
                                        "options_uk": ["MIDI-контролер до ПК (найкраще для ШІ/DAW)", "Автономна драм-машина/грувбокс без ПК"],
                                    },
                                    {
                                        "id": 2,
                                        "question_uk": "Що важливіше — педи під біти чи клавіші?",
                                        "options_uk": ["25 клавіш + 8–16 педів (універсал)", "Тільки 16 педів (драм-машина)"],
                                    },
                                    {
                                        "id": 3,
                                        "question_uk": "Де купуємо — AliExpress ок чи тільки Україна?",
                                        "options_uk": ["AliExpress ок (дешевше)", "Тільки Україна (Rozetka/Prom/Hotline)"],
                                    },
                                ],
                            },
                            ensure_ascii=False,
                        ),
                    }
                },
            )
        return httpx.Response(404)

    interview, model_used = await generate_clarifying_interview(
        "Нам треба драм машину, синтезатор, щось таке, якийсь клавішний невеликий інструмент для написання семплів музики у зв'язку з якимось ШІ. Бюджет до 50-150 доларів США",
        use_web=False,
        transport=httpx.MockTransport(handler),
    )

    assert any(p.endswith("/api/generate") and b.get("keep_alive") == 0 for p, b in seen_requests)
    chat_reqs = [b for p, b in seen_requests if p.endswith("/api/chat")]
    assert len(chat_reqs) == 1
    assert chat_reqs[0].get("think") is True
    assert "thinking" in model_used
    assert interview["detected_category"] == "midi_synth_controller"
    assert len(interview["questions"]) == 3
    assert "Akai MPK Mini Mk3" in interview["preliminary_models"]

    html = format_interview_html(interview, model_used=model_used)
    assert "AI-Архітектор" in html
    assert "1." in html and "а)" in html


@pytest.mark.asyncio
async def test_compile_task_from_interview_builds_clean_channel_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OMNI_LOCAL_VERIFIER_URL", "http://127.0.0.1:11434")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/generate"):
            return httpx.Response(200, json={"done": True})
        return httpx.Response(
            200,
            json={
                "message": {
                    "thinking": "Building clean per-channel queries for Akai MPK Mini Mk3, Arturia MiniLab 3, M-VAVE SMK-25 II.",
                    "content": json.dumps(
                        {
                            "raw_query": "Компактний MIDI-контролер (25 клавіш + педи, USB-C/BT) для семплів та ШІ",
                            "category": "midi_synth_controller",
                            "canonical_mpns": ["Akai MPK Mini Mk3", "Arturia MiniLab 3", "Novation Launchkey Mini Mk3", "M-VAVE SMK-25 II"],
                            "tier_summary_uk": "🏆 S-клас ($110–150): Arturia MiniLab 3, Akai MPK Mini Plus\n🥇 A-клас ($85–115): Akai MPK Mini Mk3, Novation Launchkey Mini\n🥈 B-клас ($45–75): M-VAVE SMK-25 II, Donner Starrykey",
                            "channels": ["aliexpress", "rozetka", "prom", "hotline", "amazon_de"],
                            "search_queries": ["Akai MPK Mini Mk3", "Arturia MiniLab 3", "M-VAVE SMK-25 II", "Novation Launchkey Mini"],
                            "channel_queries": {
                                "aliexpress": ["M-VAVE SMK-25 II MIDI keyboard", "Akai MPK Mini Mk3", "Donner Starrypad MIDI"],
                                "rozetka": ["MIDI клавіатура Akai MPK Mini", "Arturia MiniLab 3", "Novation Launchkey Mini"],
                                "prom": ["MIDI клавіатура 25 клавіш педи", "Akai MPK Mini Mk3", "M-VAVE SMK-25"],
                                "hotline": ["Akai MPK Mini Mk3", "Arturia MiniLab 3", "Novation Launchkey Mini"],
                                "amazon_de": ["Akai MPK Mini Mk3", "Arturia MiniLab 3"],
                            },
                            "queries_i18n": {"uk": "MIDI клавіатура 25 клавіш педи", "en": "Akai MPK Mini Mk3 MIDI controller"},
                            "exclude_keywords": ["чохол", "кейс", "кабель", "підставка", "дитячий", "іграшка"],
                            "max_budget_uah": 6450,
                            "target_price_uah": 4200,
                            "next_tier_benefit_uk": "За $130–160 можна взяти автономний грувбокс (Sonicware Liven або Volca Sample 2) без ПК.",
                        },
                        ensure_ascii=False,
                    ),
                }
            },
        )

    interview = {
        "detected_category": "midi_synth_controller",
        "preliminary_models": ["Akai MPK Mini Mk3", "Arturia MiniLab 3"],
        "questions": [{"id": 1, "question_uk": "MIDI чи автономний?", "options_uk": ["MIDI до ПК", "Автономний"]}],
    }
    compiled, model_used = await compile_task_from_interview(
        "Нам треба драм машину, синтезатор, щось таке, 50-150 доларів",
        interview,
        "1а MIDI до ПК, 25 клавіш + педи, Алік і Україна ок",
        task_id="TG-MIDI-SYNTH-01",
        use_web=False,
        transport=httpx.MockTransport(handler),
    )

    assert compiled["category"] == "midi_synth_controller"
    assert "Akai MPK Mini Mk3" in compiled["canonical_mpns"]
    assert "aliexpress" in compiled["channel_queries"]
    assert "rozetka" in compiled["channel_queries"]
    assert all("нам треба" not in q.lower() for q in compiled["search_queries"])
    assert "S-клас" in compiled["tier_summary_uk"]

    preview = format_passport_preview_html(compiled, model_used=model_used)
    assert "Паспорт задачі готовий" in preview
    assert "aliexpress" in preview


@pytest.mark.asyncio
async def test_telegram_daemon_mandatory_interview_then_confirm_saves_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tasks_file = tmp_path / "relay_tasks.json"
    tasks_file.write_text(json.dumps({"manifest_version": "1.0", "tasks": []}), encoding="utf-8")

    sent_messages: list[dict[str, Any]] = []

    def tg_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent_messages.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent_messages)}})

    async def fake_interview(raw_text: str, **kwargs: Any):
        return (
            {
                "understood_goal_uk": "Компактний MIDI-контролер $50–150",
                "detected_category": "midi_synth_controller",
                "preliminary_models": ["Akai MPK Mini Mk3", "M-VAVE SMK-25 II"],
                "questions": [
                    {"id": 1, "question_uk": "MIDI до ПК чи автономний?", "options_uk": ["MIDI до ПК", "Автономний"]},
                    {"id": 2, "question_uk": "Скільки клавіш?", "options_uk": ["25 клавіш + педи", "Тільки 16 педів"]},
                ],
            },
            "ollama (gemma4:e4b + thinking)",
        )

    async def fake_compile(raw_text: str, interview: dict, answers: str, *, task_id: str, **kwargs: Any):
        return (
            {
                "task_id": task_id,
                "raw_query": "MIDI-контролер 25 клавіш + педи (Akai / Arturia / M-VAVE)",
                "category": "midi_synth_controller",
                "canonical_mpns": ["Akai MPK Mini Mk3", "M-VAVE SMK-25 II"],
                "search_queries": ["Akai MPK Mini Mk3", "M-VAVE SMK-25 II"],
                "channel_queries": {"aliexpress": ["M-VAVE SMK-25 II"], "rozetka": ["Akai MPK Mini Mk3"]},
                "channels": ["aliexpress", "rozetka"],
                "exclude_keywords": ["чохол", "іграшка"],
                "max_budget_uah": 6450.0,
            },
            "ollama (gemma4:e4b + thinking)",
        )

    monkeypatch.setattr("omni_agent.remote.telegram_bot_daemon.generate_clarifying_interview", fake_interview)
    monkeypatch.setattr("omni_agent.remote.telegram_bot_daemon.compile_task_from_interview", fake_compile)

    daemon = TelegramRelayDaemon(
        bot_token="123:ABC",
        allowed_chat_ids={777},
        tasks_path=tasks_file,
        harvester_script=tmp_path / "noop.py",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "hub.db",
        use_chrome=False,
        run_ingest=False,
        transport=httpx.MockTransport(tg_handler),
    )

    # 1. User clicks "➕ Додати товар"
    await daemon.handle_callback(777, "cb1", "add_prompt")
    assert 777 in daemon._awaiting_add_chats

    # 2. User sends rough description -> bot asks Q1/2 with clickable option buttons + custom button
    await daemon.handle_command(777, "Драм машина або синтезатор для семплів і ШІ, 50-150$")
    assert json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"] == []
    assert daemon._add_interview_sessions[777]["q_idx"] == 0
    q1_kb = sent_messages[-1]["reply_markup"]["inline_keyboard"]
    q1_cbs = [b["callback_data"] for r in q1_kb for b in r]
    assert "add_q_opt:0:0" in q1_cbs
    assert "add_q_custom:0" in q1_cbs

    # 3. User taps option button for Q1 -> bot advances to Q2/2
    await daemon.handle_callback(777, "cb_q1", "add_q_opt:0:0")
    assert daemon._add_interview_sessions[777]["q_idx"] == 1
    assert "Питання 2/2" in sent_messages[-1]["text"]

    # 4. User taps "Свій варіант" and types custom answer for Q2 -> bot compiles Task Passport preview
    await daemon.handle_callback(777, "cb_q2c", "add_q_custom:1")
    await daemon.handle_command(777, "25 клавіш + педи + автономний звук")
    assert json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"] == []
    assert daemon._add_interview_sessions[777]["stage"] == "awaiting_confirm"
    assert any("Паспорт задачі готовий" in m["text"] for m in sent_messages)

    # 5. User taps "✅ Зберегти і в роботу" -> saved to relay_tasks.json!
    await daemon.handle_callback(777, "cb2", "add_confirm")
    saved_tasks = json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"]
    assert len(saved_tasks) == 1
    assert saved_tasks[0]["category"] == "midi_synth_controller"
    assert saved_tasks[0]["search_queries"] == ["Akai MPK Mini Mk3", "M-VAVE SMK-25 II"]


def test_hdmi_cable_guard_midi_speaker_filter_and_exclude_sanitizer() -> None:
    from omni_agent.core.normalizer import is_accessory_or_part
    from omni_agent.core.pipeline_telemetry import matches_positive_category_guard
    from omni_agent.remote.task_refiner import _sanitize_exclude_keywords

    # 1. Cross-language cable query must NOT drop English HDMI cables as accessories
    assert is_accessory_or_part("UGREEN 8K 60Hz HDMI 2.1 Cable 2m Braided", "Пошук якісних HDMI кабелів (2 шт.)") is False
    # Still blocks unrelated cables when buying a monitor
    assert is_accessory_or_part("UGREEN 8K HDMI 2.1 Cable 2m", "Монітор 43 4K IPS LG") is True

    # 2. midi_synth category guard blocks Bluetooth speakers, projectors, and microphones
    assert matches_positive_category_guard("Ortizan Bluetooth Speakers 40W Portable Wireless Speaker", "midi_synth") is False
    assert matches_positive_category_guard("Magcubic 8K HY300 Pro Projector Built in 5W Speaker", "midi_synth") is False
    assert matches_positive_category_guard("DJI Mic Mini 2 Compact Wireless Audio", "midi_synth") is False
    assert matches_positive_category_guard("M-VAVE SMK-25 II 25-Keys Bluetooth MIDI Keyboard", "midi_synth") is True
    assert matches_positive_category_guard("M-VAVE FM-1 Portable FM Synthesizer", "midi_synth") is True

    # 3. Naive LLM stop-words & interview fragments are stripped
    cleaned = _sanitize_exclude_keywords(["cheap", "broken", "no-name", "чого точно не підходить", "з пошуку", "чохол", "speaker"])
    assert cleaned == ["чохол", "speaker"]

