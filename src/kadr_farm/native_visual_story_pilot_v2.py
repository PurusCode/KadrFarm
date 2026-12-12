"""Ten-beat native-graphics visual-history pilot for KadrFarm.

Uses the isolated Visual History Design V1 layer, the existing runtime
VisualStoryPlan 2.0, Professional Browser Renderer V2 and the pinned local
Kokoro Dima voice. No external media, API, model fallback or new renderer.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import load_settings
from .visual_history_design_v1 import (
    MotifDefinition,
    MotionCue,
    VisualBeat,
    VisualHistoryDesign,
    compile_visual_history_design,
)
from .visual_professional_pipeline_v2 import render_professional_plan
from .visual_story_v2 import Layer, VisualObject

PILOT_VERSION = "2.0.0"
VOICE_NAME = "dima"
VOICE_SPEED = 0.9
SAMPLE_RATE = 24000


def _text(
    object_id: str,
    value: str,
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    size: int = 42,
    color: str = "#F4F6F8",
    weight: int = 720,
    align: str = "left",
    continuity_id: str | None = None,
    z: int = 5,
) -> VisualObject:
    return VisualObject(
        object_id=object_id,
        continuity_id=continuity_id,
        kind="text",
        role="headline" if size >= 58 else "explanation",
        layer=Layer(x=x, y=y, width=width, height=height, z_index=z),
        content={
            "text": value,
            "font_size": size,
            "font_weight": weight,
            "alignment": align,
            "vertical_align": "center",
            "line_height": 1.08,
            "letter_spacing": -0.3,
            "padding": 4,
        },
        appearance={"color": color},
    )


def _shape(
    object_id: str,
    shape_type: str,
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    fill: str = "#0B1422",
    stroke: str = "#55D6C2",
    stroke_width: int = 4,
    continuity_id: str | None = None,
    z: int = 2,
    content_extra: dict[str, Any] | None = None,
) -> VisualObject:
    content: dict[str, Any] = {"shape_type": shape_type}
    if content_extra:
        content.update(content_extra)
    return VisualObject(
        object_id=object_id,
        continuity_id=continuity_id,
        kind="shape",
        role="graphic",
        layer=Layer(x=x, y=y, width=width, height=height, z_index=z),
        content=content,
        appearance={"fill": fill, "stroke": stroke, "stroke_width": stroke_width},
    )


def _ring(x: float, y: float, size: float = 0.22, *, object_id: str = "motif_ring") -> VisualObject:
    return _shape(
        object_id, "ellipse", x=x, y=y, width=size, height=size * 1.15,
        fill="#0B1422", stroke="#55D6C2", stroke_width=5,
        continuity_id="motif.signal_ring", z=2,
    )


def _dot(x: float, y: float, size: float = 0.035) -> VisualObject:
    return _shape(
        "motif_dot", "circle", x=x, y=y, width=size, height=size,
        fill="#F2AE66", stroke="#F2AE66", stroke_width=2,
        continuity_id="motif.signal_dot", z=8,
    )


def _path(
    object_id: str,
    x: float,
    y: float,
    width: float,
    height: float,
    *,
    start: tuple[float, float] = (0.03, 0.5),
    end: tuple[float, float] = (0.97, 0.5),
    color: str = "#55D6C2",
    continuity: bool = False,
    arrow: bool = False,
    z: int = 3,
) -> VisualObject:
    return _shape(
        object_id, "arrow" if arrow else "line", x=x, y=y, width=width, height=height,
        fill="#0B1422", stroke=color, stroke_width=5,
        continuity_id="motif.signal_path" if continuity else None,
        z=z,
        content_extra={"start": list(start), "end": list(end)},
    )


def _graph(
    object_id: str,
    *,
    x: float,
    y: float,
    width: float,
    height: float,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> VisualObject:
    return VisualObject(
        object_id=object_id,
        kind="node_graph",
        role="explanation",
        layer=Layer(x=x, y=y, width=width, height=height, z_index=4),
        content={
            "layout": "custom",
            "nodes": nodes,
            "edges": [
                {**edge, "relation": edge.get("relation", "flows_to")}
                for edge in edges
            ],
        },
        appearance={},
    )


def _cue(
    event_id: str,
    target_id: str,
    action: str,
    progress: float,
    params: dict[str, Any] | None = None,
    duration_ratio: float = 0.16,
) -> MotionCue:
    return MotionCue(
        event_id=event_id,
        target_id=target_id,
        action=action,
        progress=progress,
        duration_ratio=duration_ratio,
        params=params or {},
    )


def build_visual_history_design() -> VisualHistoryDesign:
    """Author the second pilot's whole-video visual arc and ten beat plans."""
    teal = "#55D6C2"
    amber = "#F2AE66"
    muted = "#A9B6C7"
    beats = [
        VisualBeat(
            beat_id="signal",
            speech_text="Мы замечаем один сигнал — и иногда слишком быстро принимаем его за всю картину.",
            editorial_purpose="Открыть тему образом одного заметного сигнала, который ошибочно принимается за целое.",
            visual_summary="Одиночная световая точка входит в орбиту; незавершённая линия намекает на недостающий контекст.",
            relation_to_previous="introduces",
            objects=[
                _text("signal_title", "ОДИН СИГНАЛ —\nНЕ ВСЯ КАРТИНА", x=0.36, y=0.29, width=0.58, height=0.25, size=72, weight=850),
                _text("signal_subtitle", "Первое впечатление ещё не объяснение", x=0.34, y=0.52, width=0.56, height=0.10, size=27, color=muted),
                _ring(0.73, 0.50, 0.24),
                _dot(0.57, 0.68),
                _path("motif_path", 0.55, 0.78, 0.50, 0.045, start=(0.02, 0.5), end=(0.96, 0.5), continuity=True),
                _shape("signal_fragment_a", "circle", x=0.15, y=0.76, width=0.025, height=0.025, fill=teal, stroke=teal, stroke_width=1, z=2),
                _shape("signal_fragment_b", "circle", x=0.25, y=0.70, width=0.018, height=0.018, fill=amber, stroke=amber, stroke_width=1, z=2),
            ],
            motion_cues=[
                _cue("signal_title_reveal", "signal_title", "fade_in", 0.04),
                _cue("signal_dot_move", "motif_dot", "move", 0.22, {"x": 0.73, "y": 0.50}, 0.18),
                _cue("signal_ring_pulse", "motif_ring", "scale", 0.40, {"factor": 1.12}, 0.14),
                _cue("signal_trail_draw", "motif_path", "draw", 0.58, duration_ratio=0.18),
            ],
        ),
        VisualBeat(
            beat_id="context",
            speech_text="Сигнал становится понятнее только тогда, когда мы возвращаем его в контекст.",
            editorial_purpose="Показать, что отдельное наблюдение приобретает смысл через связи и окружение.",
            visual_summary="Точка проходит по временной линии; соседние фрагменты собираются в контекст вокруг неё.",
            relation_to_previous="extends",
            objects=[
                _text("context_title", "ВЕРНИ СИГНАЛ В КОНТЕКСТ", x=0.50, y=0.17, width=0.82, height=0.12, size=50, align="center", weight=820),
                _path("motif_path", 0.50, 0.61, 0.80, 0.06, continuity=True),
                _ring(0.32, 0.61, 0.17),
                _dot(0.22, 0.61),
                _shape("context_node_before", "rounded_rectangle", x=0.19, y=0.61, width=0.16, height=0.15, fill="#17263A", stroke="#49617B", stroke_width=2, z=2),
                _shape("context_node_now", "rounded_rectangle", x=0.50, y=0.61, width=0.18, height=0.17, fill="#173A3A", stroke=teal, stroke_width=3, z=2),
                _shape("context_node_after", "rounded_rectangle", x=0.81, y=0.61, width=0.16, height=0.15, fill="#17263A", stroke="#49617B", stroke_width=2, z=2),
                _text("context_before", "ДО", x=0.19, y=0.61, width=0.13, height=0.08, size=24, color=muted, align="center"),
                _text("context_now", "СИГНАЛ", x=0.50, y=0.61, width=0.15, height=0.08, size=25, color=teal, align="center"),
                _text("context_after", "ПОСЛЕ", x=0.81, y=0.61, width=0.13, height=0.08, size=24, color=muted, align="center"),
                _text("context_footer", "Значение появляется в связях между событиями", x=0.50, y=0.85, width=0.78, height=0.08, size=25, color=muted, align="center", weight=550),
            ],
            motion_cues=[
                _cue("context_title_reveal", "context_title", "fade_in", 0.04),
                _cue("context_line_draw", "motif_path", "draw", 0.14, duration_ratio=0.20),
                _cue("context_dot_travel", "motif_dot", "move", 0.42, {"x": 0.81, "y": 0.61}, 0.22),
                _cue("context_now_highlight", "context_node_now", "highlight", 0.65, {"color": teal}),
            ],
        ),
        VisualBeat(
            beat_id="separate",
            speech_text="Поэтому сначала отделим наблюдение от объяснения, которое мы ему уже придумали.",
            editorial_purpose="Разделить факт наблюдения и интерпретацию, не позволяя им сливаться.",
            visual_summary="Одна исходная точка разветвляется на две отдельные траектории: наблюдение и интерпретацию.",
            relation_to_previous="contrasts",
            objects=[
                _text("separate_title", "ДВА СЛОЯ ОДНОЙ МЫСЛИ", x=0.50, y=0.16, width=0.82, height=0.12, size=49, align="center", weight=820),
                _dot(0.50, 0.43),
                _path("motif_path", 0.50, 0.52, 0.42, 0.34, start=(0.50, 0.02), end=(0.05, 0.94), continuity=True, color=teal),
                _path("interpretation_branch", 0.66, 0.52, 0.42, 0.34, start=(0.05, 0.02), end=(0.95, 0.94), color=amber),
                _shape("observation_orbit", "ellipse", x=0.27, y=0.70, width=0.26, height=0.20, fill="#142E32", stroke=teal, stroke_width=4, continuity_id="motif.signal_ring", z=3),
                _shape("interpretation_orbit", "ellipse", x=0.73, y=0.70, width=0.26, height=0.20, fill="#30263B", stroke="#9B83C7", stroke_width=4, z=3),
                _text("observation_label", "НАБЛЮДЕНИЕ", x=0.27, y=0.70, width=0.22, height=0.09, size=29, color=teal, align="center", weight=800),
                _text("interpretation_label", "ИНТЕРПРЕТАЦИЯ", x=0.73, y=0.70, width=0.26, height=0.09, size=26, color="#D6BCE8", align="center", weight=800),
                _text("separate_footer", "Что произошло?  ≠  Что это означает?", x=0.50, y=0.91, width=0.70, height=0.06, size=24, color=muted, align="center", weight=550),
            ],
            motion_cues=[
                _cue("separate_left_branch", "motif_path", "draw", 0.12, duration_ratio=0.20),
                _cue("separate_right_branch", "interpretation_branch", "draw", 0.34, duration_ratio=0.20),
                _cue("separate_dot_left", "motif_dot", "move", 0.58, {"x": 0.27, "y": 0.70}, 0.18),
                _cue("separate_observation_emphasis", "observation_orbit", "highlight", 0.72, {"color": teal}),
            ],
        ),
        VisualBeat(
            beat_id="hypothesis",
            speech_text="Из наблюдений можно собрать гипотезу. Но гипотеза должна оставаться проверяемой.",
            editorial_purpose="Показать гипотезу как временную конструкцию, а не окончательный ответ.",
            visual_summary="Отдельные элементы соединяются вокруг кольца гипотезы, которое остаётся открытым для проверки.",
            relation_to_previous="extends",
            objects=[
                _text("hypothesis_title", "СОБЕРИ ГИПОТЕЗУ", x=0.50, y=0.16, width=0.75, height=0.12, size=52, align="center", weight=850),
                _ring(0.50, 0.53, 0.31),
                _dot(0.31, 0.53),
                _path("motif_path", 0.50, 0.53, 0.66, 0.26, start=(0.03, 0.90), end=(0.97, 0.10), continuity=True),
                _shape("hypothesis_token_a", "circle", x=0.19, y=0.76, width=0.08, height=0.08, fill="#17263A", stroke="#49617B", stroke_width=3),
                _shape("hypothesis_token_b", "circle", x=0.81, y=0.76, width=0.08, height=0.08, fill="#17263A", stroke="#49617B", stroke_width=3),
                _text("hypothesis_formula", "НАБЛЮДЕНИЕ  +  ОБЪЯСНЕНИЕ", x=0.50, y=0.51, width=0.52, height=0.13, size=28, align="center", weight=850),
                _text("hypothesis_note", "Гипотеза — это вопрос, который можно проверить", x=0.50, y=0.89, width=0.78, height=0.07, size=24, color=muted, align="center", weight=550),
            ],
            motion_cues=[
                _cue("hypothesis_path_draw", "motif_path", "draw", 0.10, duration_ratio=0.22),
                _cue("hypothesis_ring_grow", "motif_ring", "scale", 0.36, {"factor": 1.10}),
                _cue("hypothesis_signal_move", "motif_dot", "move", 0.58, {"x": 0.50, "y": 0.53}, 0.18),
                _cue("hypothesis_formula_reveal", "hypothesis_formula", "fade_in", 0.70),
            ],
        ),
        VisualBeat(
            beat_id="falsify",
            speech_text="До проверки нужно решить, какой результат поддержит гипотезу, а какой заставит от неё отказаться.",
            editorial_purpose="Ввести симметричные критерии подтверждения и опровержения до получения результата.",
            visual_summary="Гипотеза становится развилкой с двумя равноправными исходами, а не воротами только для согласия.",
            relation_to_previous="extends",
            objects=[
                _text("falsify_title", "ПРОВЕРКА ДОЛЖНА ДОПУСКАТЬ ОТКАЗ", x=0.50, y=0.15, width=0.88, height=0.12, size=43, align="center", weight=820),
                _dot(0.50, 0.34),
                _path("motif_path", 0.50, 0.48, 0.62, 0.35, start=(0.50, 0.02), end=(0.10, 0.95), continuity=True, color=teal),
                _path("counter_branch", 0.68, 0.48, 0.62, 0.35, start=(0.08, 0.02), end=(0.90, 0.95), color=amber),
                _shape("support_gate", "rounded_rectangle", x=0.28, y=0.73, width=0.28, height=0.22, fill="#142E32", stroke=teal, stroke_width=4, z=3),
                _shape("reject_gate", "rounded_rectangle", x=0.72, y=0.73, width=0.28, height=0.22, fill="#30263B", stroke=amber, stroke_width=4, z=3),
                _text("support_label", "ПОДТВЕРЖДАЕТ", x=0.28, y=0.73, width=0.24, height=0.09, size=25, color=teal, align="center", weight=850),
                _text("reject_label", "ПРОТИВОРЕЧИТ", x=0.72, y=0.73, width=0.24, height=0.09, size=25, color=amber, align="center", weight=850),
                _text("falsify_footer", "Оба исхода должны быть возможны заранее", x=0.50, y=0.91, width=0.72, height=0.055, size=22, color=muted, align="center", weight=550),
            ],
            motion_cues=[
                _cue("falsify_support_draw", "motif_path", "draw", 0.12, duration_ratio=0.20),
                _cue("falsify_counter_draw", "counter_branch", "draw", 0.34, duration_ratio=0.20),
                _cue("falsify_dot_reject", "motif_dot", "move", 0.57, {"x": 0.72, "y": 0.73}, 0.17),
                _cue("falsify_reject_highlight", "reject_gate", "highlight", 0.73, {"color": amber}),
            ],
        ),
        VisualBeat(
            beat_id="filter",
            speech_text="Иначе внимание будет цепляться за совпадения и отфильтровывать неудобные сигналы.",
            editorial_purpose="Визуализировать избирательное внимание как механизм прохождения только удобных сигналов.",
            visual_summary="Поток сигналов проходит через линзу отбора; совпадающие продолжаются, неудобные остаются за пределами выбранной версии.",
            relation_to_previous="contrasts",
            objects=[
                _text("filter_title", "КОГДА МЫ ВИДИМ ТОЛЬКО СОВПАДЕНИЯ", x=0.50, y=0.16, width=0.88, height=0.12, size=43, align="center", weight=820),
                _ring(0.50, 0.52, 0.29),
                _dot(0.22, 0.52),
                _path("motif_path", 0.50, 0.52, 0.72, 0.12, continuity=True),
                _path("filtered_out_path", 0.50, 0.77, 0.55, 0.12, start=(0.05, 0.15), end=(0.92, 0.90), color=amber),
                _shape("matching_signal", "circle", x=0.79, y=0.52, width=0.075, height=0.075, fill=teal, stroke=teal, stroke_width=2),
                _shape("counter_signal", "circle", x=0.77, y=0.81, width=0.06, height=0.06, fill=amber, stroke=amber, stroke_width=2),
                _text("matching_label", "СОВПАДАЕТ", x=0.79, y=0.65, width=0.22, height=0.07, size=24, color=teal, align="center", weight=800),
                _text("counter_label", "НЕ СОВПАДАЕТ", x=0.77, y=0.90, width=0.26, height=0.06, size=22, color=amber, align="center", weight=800),
            ],
            motion_cues=[
                _cue("filter_ring_emphasis", "motif_ring", "highlight", 0.14, {"color": teal}),
                _cue("filter_main_stream", "motif_path", "draw", 0.30, duration_ratio=0.20),
                _cue("filter_dot_through", "motif_dot", "move", 0.52, {"x": 0.79, "y": 0.52}, 0.18),
                _cue("filter_counter_stream", "filtered_out_path", "draw", 0.69, duration_ratio=0.16),
            ],
        ),
        VisualBeat(
            beat_id="compare",
            speech_text="Поставим прогноз и результат на одну шкалу. Расхождение станет видимым, а не спрятанным.",
            editorial_purpose="Сделать расхождение между ожиданием и наблюдением центральным объектом кадра.",
            visual_summary="Две траектории идут по общей шкале, а вертикальный маркер показывает расстояние между прогнозом и результатом.",
            relation_to_previous="extends",
            objects=[
                _text("compare_title", "ПРОГНОЗ  /  РЕЗУЛЬТАТ", x=0.50, y=0.15, width=0.80, height=0.12, size=50, align="center", weight=830),
                _ring(0.66, 0.57, 0.18),
                _dot(0.18, 0.40),
                _path("motif_path", 0.50, 0.73, 0.74, 0.055, continuity=True),
                _path("forecast_track", 0.50, 0.43, 0.76, 0.32, start=(0.02, 0.25), end=(0.98, 0.25), color=amber),
                _path("observed_track", 0.50, 0.43, 0.76, 0.32, start=(0.02, 0.78), end=(0.98, 0.52), color=teal),
                _path("difference_marker", 0.84, 0.43, 0.04, 0.30, start=(0.50, 0.25), end=(0.50, 0.78), color="#F4F6F8"),
                _text("forecast_label", "ПРОГНОЗ", x=0.21, y=0.28, width=0.18, height=0.07, size=23, color=amber, align="center", weight=800),
                _text("observed_label", "РЕЗУЛЬТАТ", x=0.21, y=0.62, width=0.20, height=0.07, size=23, color=teal, align="center", weight=800),
                _text("difference_label", "РАСХОЖДЕНИЕ", x=0.82, y=0.84, width=0.25, height=0.07, size=22, color=muted, align="center", weight=800),
            ],
            motion_cues=[
                _cue("compare_forecast_draw", "forecast_track", "draw", 0.10, duration_ratio=0.18),
                _cue("compare_actual_draw", "observed_track", "draw", 0.30, duration_ratio=0.18),
                _cue("compare_difference_mark", "difference_marker", "draw", 0.54, duration_ratio=0.17),
                _cue("compare_dot_to_gap", "motif_dot", "move", 0.72, {"x": 0.84, "y": 0.43}, 0.14),
            ],
        ),
        VisualBeat(
            beat_id="update",
            speech_text="Когда наблюдение расходится с прогнозом, меняем объяснение — не подгоняем факт.",
            editorial_purpose="Показать корректировку модели как реакцию на данные, а не подмену наблюдения.",
            visual_summary="Старая связь размыкается, модель смещается к наблюдению и строит обновлённую причинную связь.",
            relation_to_previous="resolves",
            objects=[
                _text("update_title", "ОБНОВИ ОБЪЯСНЕНИЕ", x=0.50, y=0.16, width=0.76, height=0.12, size=52, align="center", weight=830),
                _ring(0.34, 0.56, 0.21),
                _dot(0.18, 0.56),
                _path("motif_path", 0.50, 0.56, 0.68, 0.08, continuity=True),
                _shape("old_model", "rounded_rectangle", x=0.30, y=0.56, width=0.24, height=0.20, fill="#30263B", stroke="#9B83C7", stroke_width=3),
                _shape("new_model", "rounded_rectangle", x=0.73, y=0.56, width=0.28, height=0.23, fill="#142E32", stroke=teal, stroke_width=4),
                _text("old_model_label", "СТАРАЯ\nВЕРСИЯ", x=0.30, y=0.56, width=0.19, height=0.15, size=25, color="#D6BCE8", align="center", weight=800),
                _text("new_model_label", "ОБНОВЛЁННАЯ\nМОДЕЛЬ", x=0.73, y=0.56, width=0.23, height=0.16, size=24, color=teal, align="center", weight=800),
                _text("update_footer", "Меняем объяснение, а не переписываем наблюдение", x=0.50, y=0.87, width=0.82, height=0.08, size=24, color=muted, align="center", weight=550),
            ],
            motion_cues=[
                _cue("update_old_model_fade", "old_model", "fade_in", 0.05),
                _cue("update_new_model_reveal", "new_model", "fade_in", 0.30),
                _cue("update_dot_travel", "motif_dot", "move", 0.52, {"x": 0.73, "y": 0.56}, 0.20),
                _cue("update_ring_shift", "motif_ring", "move", 0.65, {"x": 0.73, "y": 0.56}, 0.18),
                _cue("update_new_model_highlight", "new_model", "highlight", 0.80, {"color": teal}),
            ],
        ),
        VisualBeat(
            beat_id="cycle",
            speech_text="Проверка — не разовый фильтр, а цикл: вопрос, наблюдение, сравнение, обновление.",
            editorial_purpose="Собрать метод проверки в повторяемую последовательность, способную запускаться заново.",
            visual_summary="Четыре этапа соединяются в замкнутый цикл; движущаяся точка возвращается к вопросу.",
            relation_to_previous="extends",
            objects=[
                _text("cycle_title", "ПРОВЕРКА — ЭТО ЦИКЛ", x=0.50, y=0.15, width=0.78, height=0.12, size=52, align="center", weight=830),
                _ring(0.50, 0.55, 0.24),
                _dot(0.50, 0.34),
                _path("motif_path", 0.50, 0.55, 0.72, 0.52, start=(0.50, 0.02), end=(0.50, 0.98), continuity=True),
                _graph("verification_cycle", x=0.50, y=0.58, width=0.82, height=0.64,
                       nodes=[
                           {"node_id": "question", "label": "ВОПРОС", "subtitle": "что проверить", "x": 0.50, "y": 0.10},
                           {"node_id": "observe", "label": "НАБЛЮДЕНИЕ", "subtitle": "что случилось", "x": 0.87, "y": 0.50},
                           {"node_id": "compare", "label": "СРАВНЕНИЕ", "subtitle": "где разница", "x": 0.50, "y": 0.90},
                           {"node_id": "update", "label": "ОБНОВЛЕНИЕ", "subtitle": "что меняем", "x": 0.13, "y": 0.50},
                       ],
                       edges=[
                           {"from": "question", "to": "observe"},
                           {"from": "observe", "to": "compare"},
                           {"from": "compare", "to": "update"},
                           {"from": "update", "to": "question"},
                       ]),
                _text("cycle_footer", "Новый результат становится основанием следующего вопроса", x=0.50, y=0.91, width=0.86, height=0.05, size=20, color=muted, align="center", weight=550),
            ],
            motion_cues=[
                _cue("cycle_graph_draw", "verification_cycle", "draw", 0.10, duration_ratio=0.24),
                _cue("cycle_dot_return", "motif_dot", "move", 0.48, {"x": 0.50, "y": 0.34}, 0.22),
                _cue("cycle_ring_highlight", "motif_ring", "highlight", 0.73, {"color": teal}),
            ],
        ),
        VisualBeat(
            beat_id="closing",
            speech_text="Уверенность может запустить поиск. Надёжность появляется, когда вывод выдерживает проверку.",
            editorial_purpose="Завершить рассказ выводом и вернуть образ сигнала в более зрелое состояние.",
            visual_summary="Точка проходит через кольцо и остаётся на открытом пути; исходный мотив замыкает историю новым смыслом.",
            relation_to_previous="resolves",
            objects=[
                _text("closing_title", "УВЕРЕННОСТЬ\nЗАПУСКАЕТ ПОИСК", x=0.36, y=0.31, width=0.55, height=0.27, size=66, weight=850),
                _text("closing_final", "ПРОВЕРКА ДАЁТ ОСНОВАНИЕ ДОВЕРЯТЬ", x=0.38, y=0.63, width=0.58, height=0.10, size=28, color=teal, weight=820),
                _ring(0.74, 0.49, 0.23),
                _dot(0.57, 0.68),
                _path("motif_path", 0.66, 0.78, 0.48, 0.045, continuity=True),
                _text("closing_footer", "Сигнал → вопрос → проверка → более надёжный вывод", x=0.50, y=0.90, width=0.80, height=0.06, size=22, color=muted, align="center", weight=550),
            ],
            motion_cues=[
                _cue("closing_title_reveal", "closing_title", "fade_in", 0.05),
                _cue("closing_final_reveal", "closing_final", "fade_in", 0.31),
                _cue("closing_dot_arrive", "motif_dot", "move", 0.53, {"x": 0.74, "y": 0.49}, 0.20),
                _cue("closing_ring_pulse", "motif_ring", "scale", 0.73, {"factor": 1.13}),
                _cue("closing_path_draw", "motif_path", "draw", 0.82, duration_ratio=0.12),
            ],
        ),
    ]

    return VisualHistoryDesign(
        title="От догадки к проверенному решению",
        visual_thesis="Надёжный вывод возникает не из силы первого впечатления, а из цикла проверки, сопоставления и обновления объяснения.",
        arc_summary=(
            "Один заметный сигнал отделяется от целой картины; возвращается в контекст; "
            "разводится наблюдение и интерпретация; превращается в проверяемую гипотезу; "
            "проходит симметричные критерии подтверждения и опровержения; сталкивается с "
            "избирательным вниманием; сравнивается с результатом; обновляет модель и "
            "возвращается в повторяемый цикл проверки. Финал возвращает исходный сигнал "
            "уже как начало обоснованного поиска, а не как доказательство."
        ),
        width=1920,
        height=1080,
        fps=25,
        background="#0B1422",
        safe_area_margin=0.055,
        style={
            "foreground": "#F4F6F8",
            "muted": muted,
            "accent": teal,
            "accent_secondary": amber,
            "surface": "#17263A",
            "surface_secondary": "#21344B",
            "palette": ["#F4F6F8", muted, teal, amber, "#9B83C7"],
            "font_display": "Arial",
            "font_body": "Arial",
            "grain_opacity": 0.025,
            "vignette_opacity": 0.22,
        },
        motifs=[
            MotifDefinition(
                continuity_id="motif.signal_dot",
                meaning="Один наблюдаемый сигнал, который перемещается от первого впечатления к проверенному выводу.",
                min_occurrences=10,
                min_spatial_delta=0.20,
            ),
            MotifDefinition(
                continuity_id="motif.signal_ring",
                meaning="Контекст/рамка проверки; в ключевых сценах принимает сигнал и меняет положение.",
                min_occurrences=7,
                min_spatial_delta=0.15,
            ),
            MotifDefinition(
                continuity_id="motif.signal_path",
                meaning="Путь рассуждения, который связывает состояния визуальной истории.",
                min_occurrences=8,
                min_spatial_delta=0.05,
            ),
        ],
        beats=beats,
        # Pilot-specific acceptance target: every beat contains at least one
        # authored non-fade transformation, path draw, emphasis or update.
        min_motion_events_per_beat=1,
    )


def _create_silent_wavs(audio_dir: Path, beat_texts: list[str]) -> list[dict[str, Any]]:
    audio_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for index, _text_value in enumerate(beat_texts, start=1):
        # Explicit visual-only mode: fixed 4.5-second synthetic silent segments.
        # This is not a speech-duration estimate and never used in voice mode.
        duration = 4.5
        frames = int(round(duration * SAMPLE_RATE))
        filename = f"{index:02d}_silent.wav"
        path = audio_dir / filename
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(SAMPLE_RATE)
            wav.writeframes(b"\x00\x00" * frames)
        rows.append({
            "file": filename,
            "duration_seconds": frames / SAMPLE_RATE,
            "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    return rows


def _synthesize_kokoro_audio(settings: Any, audio_dir: Path, beat_texts: list[str]) -> list[dict[str, Any]]:
    from .native_visual_pilot_v1 import _check_local_kokoro_assets
    from .kokoro_engine import VOICE, synthesize_kokoro
    from .text_normalization import normalize_for_speech

    _check_local_kokoro_assets(settings)
    if VOICE != VOICE_NAME:
        raise RuntimeError(f"Pinned Kokoro voice mismatch: expected {VOICE_NAME}, got {VOICE}")
    prepared = []
    for index, text_value in enumerate(beat_texts, start=1):
        unit_id = f"history_v1_u{index:02d}"
        normalized = normalize_for_speech(text_value)
        prepared.append((unit_id, {"heading": f"beat_{index:02d}"}, text_value, normalized))
    manifest = synthesize_kokoro(settings, prepared, audio_dir, speed=VOICE_SPEED)
    if manifest.get("status") != "complete":
        raise RuntimeError(f"Kokoro visual-history pilot was not completed: {manifest.get('status')}")
    by_id = {str(row.get("id")): dict(row) for row in manifest.get("blocks", [])}
    rows = [by_id.get(f"history_v1_u{index:02d}") for index in range(1, len(beat_texts) + 1)]
    if any(row is None for row in rows):
        raise RuntimeError("Kokoro manifest is missing one or more visual-history WAV blocks")
    return rows  # type: ignore[return-value]


def _new_run_dir(output_root: Path) -> Path:
    output_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    run_dir = output_root / f"run_{stamp}"
    run_dir.mkdir(parents=False, exist_ok=False)
    return run_dir


def run_native_visual_story_pilot_v2(
    output_dir: str | Path = "output/native_visual_story_pilot_v2",
    *,
    silent_preview: bool = False,
    crf: int = 19,
) -> dict[str, Any]:
    settings = load_settings()
    if not shutil.which(str(settings.ffmpeg)):
        raise RuntimeError(f"FFmpeg executable not found: {settings.ffmpeg}")
    if not shutil.which(str(settings.ffprobe)):
        raise RuntimeError(f"FFprobe executable not found: {settings.ffprobe}")
    try:
        import playwright  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Playwright is required; install the existing project [visual] extra") from exc

    design = build_visual_history_design()
    run_dir = _new_run_dir(Path(output_dir).resolve())
    audio_dir = run_dir / "audio"
    beat_texts = [beat.speech_text for beat in design.beats]
    audio_rows = (
        _create_silent_wavs(audio_dir, beat_texts)
        if silent_preview
        else _synthesize_kokoro_audio(settings, audio_dir, beat_texts)
    )
    plan, design_report = compile_visual_history_design(design, audio_rows)

    plan_path = run_dir / "visual_story_plan.json"
    plan_path.write_text(json.dumps(plan.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8")
    design_path = run_dir / "visual_history_design.json"
    design_path.write_text(json.dumps(design.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8")
    design_report_path = run_dir / "visual_history_design_audit.json"
    design_report_path.write_text(json.dumps(design_report, ensure_ascii=False, indent=2), encoding="utf-8")

    output_path = run_dir / "video.mp4"
    result = render_professional_plan(
        plan,
        plan_path=plan_path,
        output_path=output_path,
        settings=settings,
        work_dir=run_dir / "work",
        asset_cache=run_dir / "asset_cache",
        clean_work=False,
        crf=crf,
    )

    audit_path = Path(str(result["audit"]))
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    if audit.get("media_assets"):
        raise RuntimeError("Native visual-history pilot unexpectedly resolved media assets")
    audit["visual_history_design"] = design_report
    audit["native_visual_story_pilot_v2"] = {
        "version": PILOT_VERSION,
        "native_graphics_only": True,
        "external_media_objects": 0,
        "external_media_requests": 0,
        "renderer": "existing Professional Browser Renderer V2 / Chromium / FFmpeg",
        "runtime_contract": "existing VisualStoryPlan 2.0",
        "design_layer": "Visual History Design V1",
        "audio_mode": "silent_visual_test" if silent_preview else "local_kokoro_dima",
        "voice": None if silent_preview else VOICE_NAME,
        "voice_speed": None if silent_preview else VOICE_SPEED,
        "production_pipeline_modified": False,
        "cp06_authoring_adapter_used": False,
    }
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    report = {
        "status": "complete",
        "pilot_version": PILOT_VERSION,
        "title": design.title,
        "video": str(output_path),
        "contact_sheet": result.get("contact_sheet"),
        "audit": str(audit_path),
        "preflight_report": result.get("preflight_report"),
        "visual_history_design": str(design_path),
        "visual_history_design_audit": str(design_report_path),
        "duration_sec": result.get("duration_sec"),
        "resolution": [plan.width, plan.height],
        "fps": plan.fps,
        "shots": len(plan.shots),
        "objects": sum(len(shot.objects) for shot in plan.shots),
        "events": sum(len(shot.events) for shot in plan.shots),
        "geometry_qc": result.get("geometry_qc"),
        "external_media_objects": 0,
        "external_api_calls": 0,
        "audio_mode": "silent_visual_test" if silent_preview else "local_kokoro_dima",
        "run_dir": str(run_dir),
    }
    (run_dir / "run_manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kadr-farm-native-visual-story-pilot-v2",
        description="Ten-beat native graphics pilot compiled by Visual History Design V1",
    )
    parser.add_argument("--output-dir", default="output/native_visual_story_pilot_v2")
    parser.add_argument("--silent-preview", action="store_true", help="Use explicitly synthetic silent WAVs; no speech is generated")
    parser.add_argument("--crf", type=int, default=19)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        report = run_native_visual_story_pilot_v2(args.output_dir, silent_preview=args.silent_preview, crf=args.crf)
        print("\nKadrFarm Native Visual Story Pilot V2 complete")
        for key, value in report.items():
            print(f"{key}: {value}")
    except KeyboardInterrupt:
        print("Stopped by user")
        raise SystemExit(130)
    except Exception as exc:
        print(f"NATIVE VISUAL STORY PILOT V2 ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise


if __name__ == "__main__":
    main()
