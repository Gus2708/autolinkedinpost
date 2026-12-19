"""Pruebas unitarias para el motor de renderizado de videos técnicos con Hyperframes."""

import os
from unittest.mock import MagicMock, patch
import pytest

from src.design_systems import EDITORIAL, SWISS, TERMINAL, get_system_by_id
from src.video_renderer import (
    TechnicalVideoStoryboard,
    extract_technical_storyboard,
    generate_technical_video,
    generate_video_composition_html,
)


def test_extract_technical_storyboard_es():
    """Verifica la extracción de storyboard técnico en español."""
    commits = [
        "perf(db): optimizar consultas n+1 en workspace billing usando eager loading",
        "fix(cache): evitar race condition con redis cluster",
    ]
    storyboard = extract_technical_storyboard(
        project_name="empresa/core-api",
        commits=commits,
        language="es",
        theme_id="terminal",
    )

    assert isinstance(storyboard, TechnicalVideoStoryboard)
    assert storyboard.project_name == "empresa/core-api"
    assert "latencia p99" in storyboard.problem_detail.lower() or "n+1" in storyboard.problem_detail.lower() or "cuello" in storyboard.problem_title.lower()
    assert len(storyboard.architecture_steps) == 3
    assert len(storyboard.metrics) == 3
    assert "github.com/empresa/core-api" in storyboard.repo_url


def test_extract_technical_storyboard_en():
    """Verifica la extracción de storyboard técnico en inglés."""
    commits = [
        "feat(auth): migrate token rotation from memory cache to distributed redis cluster",
    ]
    storyboard = extract_technical_storyboard(
        project_name="sample-project",
        commits=commits,
        language="en",
        theme_id="swiss",
    )

    assert storyboard.project_name == "sample-project"
    assert "The Architecture Bottleneck" in storyboard.problem_title
    assert "System Design & Trade-offs" in storyboard.decision_title
    assert "Measurable Engineering Impact" in storyboard.impact_title
    assert len(storyboard.architecture_steps) == 3


def test_generate_video_composition_html_themes():
    """Verifica que el HTML generado sea válido y aplique los tokens de cada sistema de diseño."""
    storyboard = extract_technical_storyboard(
        project_name="my-service",
        commits=["perf: speed up index"],
        language="es",
    )

    # 1. Probar Terminal
    html_terminal = generate_video_composition_html(storyboard, TERMINAL, duration=20.0)
    assert 'data-composition-id="main"' in html_terminal
    assert 'window.__timelines["main"] = tl;' in html_terminal
    assert "data-duration=\"20.0\"" in html_terminal
    assert "JetBrains Mono" in html_terminal

    # 2. Probar Swiss Grid
    html_swiss = generate_video_composition_html(storyboard, SWISS, duration=18.0)
    assert 'data-composition-id="main"' in html_swiss
    assert "Archivo" in html_swiss
    assert "data-duration=\"18.0\"" in html_swiss

    # 3. Probar Editorial
    html_editorial = generate_video_composition_html(storyboard, EDITORIAL, duration=20.0)
    assert 'data-composition-id="main"' in html_editorial
    assert "Bricolage Grotesque" in html_editorial or "Literata" in html_editorial


def test_generate_technical_video_graceful_failure(tmp_path):
    """Verifica que el renderer maneje fallas externas de herramientas limpiamente sin crashear."""
    with patch("subprocess.run") as mock_run:
        # Simular fallo de ejecución
        mock_proc = MagicMock()
        mock_proc.returncode = 1
        mock_proc.stderr = "hyperframes: command failed"
        mock_run.return_value = mock_proc

        result = generate_technical_video(
            project_name="test-repo",
            commits=["feat: test commit"],
            theme_id="terminal",
            output_dir=str(tmp_path / "video_out"),
        )

        assert result["success"] is False
        assert result["error"] is not None
        assert "Fallo al renderizar video" in result["error"]


def test_generate_technical_video_mocked_success(tmp_path):
    """Verifica que cuando los comandos de render y ffmpeg tienen éxito se devuelvan los paths y bytes."""
    out_dir = tmp_path / "video_out"
    raw_video = out_dir / "raw_video.mp4"
    final_video = out_dir / "video.mp4"
    poster_img = out_dir / "poster.jpg"

    def side_effect(cmd, **kwargs):
        # Crear los archivos esperados
        os.makedirs(out_dir, exist_ok=True)
        if "render" in cmd:
            raw_video.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"\x00" * 100)
        elif "poster.jpg" in str(cmd):
            poster_img.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 50)
        elif "brag.poster.mp4" in str(cmd) or final_video.name in str(cmd):
            final_video.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"\x00" * 200)

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = "Success"
        mock_proc.stderr = ""
        return mock_proc

    with patch("subprocess.run", side_effect=side_effect):
        result = generate_technical_video(
            project_name="sample-project",
            commits=["feat: test commit"],
            theme_id="swiss",
            output_dir=str(out_dir),
        )

        assert result["success"] is True
        assert result["theme_id"] == "swiss"
        assert result["theme_name"] == "Swiss Grid"
        assert result["video_bytes"] is not None
        assert len(result["video_bytes"]) > 0


def test_extract_storyboard_has_no_fabricated_metrics_or_private_leaks():
    storyboard = extract_technical_storyboard(
        project_name="example-org/whatsapp-helper",
        commits=["fix(rag): prevent duplicate recovery messages in queue"],
        language="en",
        theme_id="terminal",
    )
    blob = " ".join(
        [
            storyboard.headline,
            storyboard.problem_detail,
            storyboard.outro_title,
            storyboard.takeaway,
            *[s["name"] + " " + s["desc"] for s in storyboard.architecture_steps],
            *[m["value"] + " " + m["label"] for m in storyboard.metrics],
        ]
    ).lower()
    for forbidden in ("5,000+ skus", "5.000+ skus", "94.8%", "400ms", "68ms", "-82%", "supabase pgvector", "n8n"):
        assert forbidden not in blob


def test_video_composition_has_non_overlapping_clips_fonts_and_contrast():
    import html as html_lib
    from src.design_systems import BLUEPRINT, MONOGRAPH, LINEAR

    storyboard = extract_technical_storyboard(
        project_name="example-org/sample-repo",
        commits=["perf(api): reduce payload size by 35%"],
        language="en",
        theme_id="terminal",
    )
    html_term = generate_video_composition_html(storyboard, TERMINAL, duration=24.0)
    assert "window.__timelines = window.__timelines || {};" in html_term
    assert "GUARDAR POST" not in html_term
    assert "DESLIZÁ" not in html_term
    assert ".ts</span>" not in html_term
    assert "github.com/github.com" not in html_term
    assert html_lib.escape(TERMINAL.fonts_url) in html_term

    # Track 0 clips must be contiguous and non-overlapping
    import re
    clips = re.findall(r'data-start="([0-9.]+)" data-duration="([0-9.]+)" data-track-index="0"', html_term)
    assert len(clips) == 4
    prev_end = 0.0
    for start_s, dur_s in clips:
        start, dur = float(start_s), float(dur_s)
        assert start >= prev_end - 1e-6
        prev_end = start + dur

    # Light theme chrome uses dark translucent borders instead of invisible white
    html_mono = generate_video_composition_html(storyboard, MONOGRAPH, duration=24.0)
    assert "rgba(15, 23, 42, 0.06)" in html_mono
    assert html_lib.escape(MONOGRAPH.fonts_url) in html_mono

    # Verify blueprint and linear load their real Google Fonts
    assert html_lib.escape(BLUEPRINT.fonts_url) in generate_video_composition_html(storyboard, BLUEPRINT, duration=24.0)
    assert html_lib.escape(LINEAR.fonts_url) in generate_video_composition_html(storyboard, LINEAR, duration=24.0)


def test_generate_technical_video_falls_back_when_ffmpeg_bake_fails(tmp_path):
    out_dir = tmp_path / "video_bake_fail"
    raw_video = out_dir / "raw_video.mp4"
    final_video = out_dir / "video.mp4"
    poster_img = out_dir / "poster.jpg"

    def side_effect(cmd, **kwargs):
        os.makedirs(out_dir, exist_ok=True)
        proc = MagicMock()
        if "render" in cmd:
            raw_video.write_bytes(b"RAW_VALID_MP4_BYTES")
            proc.returncode = 0
        elif "poster.jpg" in str(cmd):
            poster_img.write_bytes(b"JPEG_BYTES")
            proc.returncode = 0
        else:
            # Simulate ffmpeg writing 0-byte corrupt output and failing
            final_video.write_bytes(b"")
            proc.returncode = 1
            proc.stderr = "ffmpeg error"
        return proc

    with patch("subprocess.run", side_effect=side_effect):
        res = generate_technical_video(
            project_name="example-org/sample-repo",
            commits=["feat: add check"],
            theme_id="terminal",
            output_dir=str(out_dir),
        )
        assert res["success"] is True
        assert res["video_bytes"] == b"RAW_VALID_MP4_BYTES"
