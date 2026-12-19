"""Native technical video renderer (Hyperframes + GSAP + HTML5/CSS).

Generates short vertical technical showcase videos (1080x1350, ~24s) grounded
strictly in real repository commits, carousel slides, and post text.
Reuses all six carousel design systems (editorial, terminal, swiss, blueprint,
monograph, linear) with accurate font, contrast, and light/dark parity.
"""

from dataclasses import dataclass
import html
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

from src.carousel_renderer import parse_carousel_slides
from src.carousel_rotation import get_next_rotating_theme
from src.design_systems import DesignSystem, get_system_by_id


@dataclass
class TechnicalVideoStoryboard:
    """Four-act technical storyboard grounded in actual repository output."""
    project_name: str
    headline: str
    problem_title: str
    problem_detail: str
    decision_title: str
    architecture_steps: List[Dict[str, str]]
    impact_title: str
    metrics: List[Dict[str, str]]
    outro_title: str
    takeaway: str
    repo_url: str
    theme_id: str = "terminal"
    language: str = "es"


_CONVENTIONAL_PREFIX_RE = re.compile(
    r"^(?:feat|fix|perf|refactor|chore|docs|test|ci|build|style)(?:\(([^)]+)\))?!?:\s*",
    re.IGNORECASE,
)

_METRIC_RE = re.compile(
    r"(?P<val>(?:[<>≤≥~]?\s*)?(?:p\d{2}\s*[:=]\s*)?[-+]?\d+(?:[.,]\d+)?\s*(?:%|ms|s|x|KB|MB|GB|req/s|rps|qps))",
    re.IGNORECASE,
)


def _strip_markdown(text: str) -> str:
    cleaned = re.sub(r"[*_`#>]+", "", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].strip()
    return f"{cut}…" if cut else f"{text[: limit - 1]}…"


def _parse_commit(raw_commit: str) -> Dict[str, str]:
    text = _strip_markdown(raw_commit)
    match = _CONVENTIONAL_PREFIX_RE.match(text)
    if match:
        scope = (match.group(1) or "core").strip()
        summary = text[match.end():].strip()
        commit_type = raw_commit.split("(", 1)[0].split(":", 1)[0].strip().lower()
    else:
        scope = "core"
        summary = text
        commit_type = "change"
    return {
        "type": commit_type or "change",
        "scope": scope or "core",
        "summary": summary or text,
        "raw": text,
    }


def _extract_real_metrics(
    sources: List[str],
    parsed_commits: List[Dict[str, str]],
    slides: List[Dict[str, Any]],
    lang_is_en: bool,
) -> List[Dict[str, str]]:
    """Extract only verifiable numbers from inputs, falling back to factual repo telemetry."""
    found: List[Dict[str, str]] = []
    seen_vals = set()

    for source in sources:
        for line in (source or "").splitlines():
            line_clean = _strip_markdown(line)
            if len(line_clean) < 4:
                continue
            for m in _METRIC_RE.finditer(line_clean):
                val = re.sub(r"\s+", " ", m.group("val")).strip()
                norm = val.lower()
                if norm in seen_vals:
                    continue
                seen_vals.add(norm)
                label = _truncate(line_clean.replace(m.group("val"), "").strip(" :-–—•,"), 64)
                if not label:
                    label = "Measured value from repo notes" if lang_is_en else "Valor citado en el repositorio"
                found.append({"value": val, "label": label})
                if len(found) == 3:
                    return found

    scopes = sorted({c["scope"] for c in parsed_commits if c["scope"]})
    commit_count = len(parsed_commits)
    slide_count = len(slides)

    fallbacks = (
        [
            {
                "value": str(commit_count) if commit_count else "1",
                "label": "Commits analyzed for this breakdown" if commit_count else "Repository change analyzed",
            },
            {
                "value": str(len(scopes)) if scopes else "1",
                "label": (f"Scopes: {', '.join(scopes[:3])}" if scopes else "Primary module updated"),
            },
            {
                "value": str(slide_count) if slide_count else "3",
                "label": "Carousel slides distilled" if slide_count else "Core architecture steps covered",
            },
        ]
        if lang_is_en
        else [
            {
                "value": str(commit_count) if commit_count else "1",
                "label": "Commits analizados en este desglose" if commit_count else "Cambio técnico analizado",
            },
            {
                "value": str(len(scopes)) if scopes else "1",
                "label": (f"Módulos: {', '.join(scopes[:3])}" if scopes else "Módulo principal intervenido"),
            },
            {
                "value": str(slide_count) if slide_count else "3",
                "label": "Láminas del carrusel sintetizadas" if slide_count else "Decisiones técnicas destacadas",
            },
        ]
    )

    for fb in fallbacks:
        if len(found) >= 3:
            break
        found.append(fb)

    return found[:3]


def _color_lightness(color: str) -> Optional[float]:
    """Return approximate perceptual lightness in [0, 1] for oklch() or hex colors."""
    c = (color or "").strip().lower()
    m_oklch = re.match(r"oklch\(\s*([0-9]*\.?[0-9]+)(%?)", c)
    if m_oklch:
        val = float(m_oklch.group(1))
        if m_oklch.group(2) == "%":
            val /= 100.0
        return max(0.0, min(1.0, val))

    m_hex = re.match(r"#([0-9a-f]{3}|[0-9a-f]{6})$", c)
    if m_hex:
        hx = m_hex.group(1)
        if len(hx) == 3:
            hx = "".join(ch * 2 for ch in hx)
        r, g, b = (int(hx[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
        # Relative luminance approximation suitable for text-contrast gating
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    return None


def _normalize_repo_url(project_name: str) -> str:
    clean = (project_name or "sample-project").strip().strip("/")
    if "/" in clean:
        return f"github.com/{clean}"
    return f"github.com/sample-user/{clean}"


def extract_technical_storyboard(
    project_name: str,
    commits: Optional[List[str]] = None,
    carousel_script: Optional[str] = None,
    post_text: Optional[str] = None,
    language: str = "es",
    theme_id: str = "terminal",
) -> TechnicalVideoStoryboard:
    """Build a factual four-act storyboard from real commits, carousel script, and post text."""
    lang = "en" if (language or "").lower().startswith("en") else "es"
    lang_is_en = lang == "en"
    safe_project = (project_name or ("sample-project" if lang_is_en else "proyecto-tecnico")).strip()

    clean_commits = [_strip_markdown(c) for c in (commits or []) if isinstance(c, str) and c.strip()]
    parsed_commits = [_parse_commit(c) for c in clean_commits]

    slides: List[Dict[str, Any]] = []
    if carousel_script and carousel_script.strip():
        try:
            slides = parse_carousel_slides(carousel_script) or []
        except Exception:
            slides = []

    post_lines = [
        _strip_markdown(ln)
        for ln in (post_text or "").splitlines()
        if _strip_markdown(ln) and not _strip_markdown(ln).startswith("#")
    ]

    # Headline: prefer cover slide title, then first post line, then first commit summary
    if slides and slides[0].get("title"):
        headline = _truncate(_strip_markdown(slides[0]["title"]), 68)
    elif post_lines:
        headline = _truncate(post_lines[0], 68)
    elif parsed_commits:
        headline = _truncate(parsed_commits[0]["summary"].capitalize(), 68)
    else:
        headline = f"{safe_project}: Architecture Notes" if lang_is_en else f"{safe_project}: Notas de Arquitectura"

    # Problem / context act
    problem_title = "The Architecture Bottleneck" if lang_is_en else "El Cuello de Botella Técnico"
    if len(slides) > 1 and (slides[1].get("body") or slides[1].get("title")):
        raw_problem = slides[1].get("body") or slides[1].get("title")
        problem_detail = _truncate(_strip_markdown(raw_problem), 135)
    elif len(post_lines) > 1:
        problem_detail = _truncate(post_lines[1], 135)
    elif parsed_commits:
        problem_detail = _truncate(parsed_commits[0]["summary"], 135)
    else:
        problem_detail = (
            "Engineering breakdown of recent repository changes."
            if lang_is_en
            else "Desglose técnico de los cambios recientes en el repositorio."
        )

    # Architecture steps (3 grounded steps)
    steps: List[Dict[str, str]] = []
    content_slides = [s for s in slides[1:-1] if s.get("title") or s.get("body")] if len(slides) > 2 else slides[1:]
    for idx, sl in enumerate(content_slides[:3], start=1):
        name = _truncate(_strip_markdown(sl.get("title") or f"Step {idx:02d}"), 48)
        desc = _truncate(_strip_markdown(sl.get("body") or sl.get("title") or ""), 130)
        tag = _truncate(_strip_markdown(sl.get("category") or ("Decision" if lang_is_en else "Decisión")), 26)
        steps.append({"step": f"{idx:02d}", "tag": tag, "name": name, "desc": desc})

    for pc in parsed_commits:
        if len(steps) >= 3:
            break
        idx = len(steps) + 1
        steps.append({
            "step": f"{idx:02d}",
            "tag": pc["scope"].upper()[:20],
            "name": _truncate(pc["summary"].capitalize(), 48),
            "desc": _truncate(pc["raw"], 130),
        })

    for ln in post_lines[1:]:
        if len(steps) >= 3:
            break
        idx = len(steps) + 1
        steps.append({
            "step": f"{idx:02d}",
            "tag": "ENGINEERING" if lang_is_en else "INGENIERÍA",
            "name": _truncate(ln, 44),
            "desc": _truncate(ln, 130),
        })

    default_steps = (
        [
            {"step": "01", "tag": "CONTEXT", "name": "Problem Isolation", "desc": "Scoped the root cause directly from repository changes."},
            {"step": "02", "tag": "CHANGE", "name": "Targeted Implementation", "desc": "Applied minimal, verifiable changes in the affected module."},
            {"step": "03", "tag": "VERIFY", "name": "Automated Checks", "desc": "Validated behavior through linting and test coverage."},
        ]
        if lang_is_en
        else [
            {"step": "01", "tag": "CONTEXTO", "name": "Aislamiento del Problema", "desc": "Causa raíz acotada directamente desde los cambios del repositorio."},
            {"step": "02", "tag": "CAMBIO", "name": "Implementación Focalizada", "desc": "Cambios mínimos y verificables sobre el módulo afectado."},
            {"step": "03", "tag": "CONTROL", "name": "Verificación Automatizada", "desc": "Validación con checks estáticos y suite de pruebas."},
        ]
    )
    while len(steps) < 3:
        steps.append(default_steps[len(steps)])

    decision_title = "System Design & Trade-offs" if lang_is_en else "Diseño de Sistema y Trade-offs"
    impact_title = "Measurable Engineering Impact" if lang_is_en else "Impacto Técnico Observado"
    metrics = _extract_real_metrics(
        sources=[post_text or "", carousel_script or "", "\n".join(clean_commits)],
        parsed_commits=parsed_commits,
        slides=slides,
        lang_is_en=lang_is_en,
    )

    outro_title = "Engineering Breakdown" if lang_is_en else "Desglose Técnico"
    scopes = sorted({c["scope"] for c in parsed_commits if c["scope"]})
    if scopes:
        scope_label = " · ".join(scopes[:4])
        takeaway = (
            f"Grounded in real commits across {scope_label}"
            if lang_is_en
            else f"Basado en commits reales en {scope_label}"
        )
    elif post_lines:
        takeaway = _truncate(post_lines[-1], 92)
    else:
        takeaway = (
            "Real commits · Real architecture decisions · Zero fluff"
            if lang_is_en
            else "Commits reales · Decisiones de arquitectura · Sin relleno"
        )

    return TechnicalVideoStoryboard(
        project_name=safe_project,
        headline=headline,
        problem_title=problem_title,
        problem_detail=problem_detail,
        decision_title=decision_title,
        architecture_steps=steps[:3],
        impact_title=impact_title,
        metrics=metrics[:3],
        outro_title=outro_title,
        takeaway=takeaway,
        repo_url=_normalize_repo_url(safe_project),
        theme_id=theme_id,
        language=lang,
    )


def generate_video_composition_html(
    storyboard: TechnicalVideoStoryboard,
    theme: DesignSystem,
    audio_path: Optional[str] = None,
    duration: float = 24.0,
) -> str:
    """Generate deterministic Hyperframes + GSAP HTML5 composition matching the active DesignSystem."""
    tokens = theme.tokens or {}
    bg_color = tokens.get("bg", "#0a0e17")
    ink_color = tokens.get("ink", "#f8fafc")
    ink_soft = tokens.get("ink-soft", "#94a3b8")
    accent_color = tokens.get("accent", "#38bdf8")
    rule_color = tokens.get("rule", "rgba(148,163,184,0.22)")
    display_font = tokens.get("display", "'JetBrains Mono', 'Archivo', monospace")
    body_font = tokens.get("body", "'Inter', sans-serif")

    bg_lightness = _color_lightness(bg_color)
    if bg_lightness is not None:
        is_dark = bg_lightness < 0.5
    else:
        is_dark = theme.id in ("terminal", "blueprint", "linear")

    accent_lightness = _color_lightness(accent_color)
    if accent_lightness is not None:
        pill_text_color = "#0a0e17" if accent_lightness > 0.65 else "#ffffff"
    else:
        pill_text_color = "#ffffff"

    lang_is_en = (storyboard.language or "es").lower().startswith("en")
    html_lang = "en" if lang_is_en else "es"

    # Surface & chrome tokens adapt properly for light vs dark themes
    chrome_surface = "rgba(255, 255, 255, 0.08)" if is_dark else "rgba(15, 23, 42, 0.06)"
    chrome_border = "rgba(255, 255, 255, 0.14)" if is_dark else "rgba(15, 23, 42, 0.14)"
    track_bg = "rgba(255, 255, 255, 0.20)" if is_dark else "rgba(15, 23, 42, 0.16)"
    card_bg = "rgba(15, 23, 42, 0.88)" if is_dark else "rgba(255, 255, 255, 0.94)"
    card_border = accent_color if theme.id == "terminal" else chrome_border
    inset_bg = "rgba(2, 6, 23, 0.65)" if is_dark else "rgba(15, 23, 42, 0.05)"
    card_shadow = (
        "0 28px 65px -18px rgba(0, 0, 0, 0.60)"
        if is_dark
        else "0 18px 42px -16px rgba(15, 23, 42, 0.14)"
    )
    badge_bg = f"color-mix(in oklch, {accent_color} 14%, transparent)"

    dur = float(duration) if duration and duration >= 12.0 else 24.0
    scale = dur / 24.0

    # Contiguous, non-overlapping clips on track 0
    t_act1_dur = 3.9 * scale
    t_act1_out = 3.55 * scale

    t_act2_start = 3.9 * scale
    t_act2_dur = 11.2 * scale
    t_act2_out = 14.75 * scale

    t_step0_in = 4.1 * scale
    t_step0_out = 7.3 * scale
    t_step1_in = 7.6 * scale
    t_step1_out = 10.8 * scale
    t_step2_in = 11.1 * scale
    t_step2_out = 14.4 * scale

    t_act3_start = 15.1 * scale
    t_act3_dur = 4.5 * scale
    t_act3_out = 19.25 * scale
    t_m0 = 15.45 * scale
    t_m1 = 16.2 * scale
    t_m2 = 16.95 * scale

    t_act4_start = 19.6 * scale
    t_act4_dur = max(dur - t_act4_start, 3.0 * scale)

    fonts_url = (
        theme.fonts_url
        or "https://fonts.googleapis.com/css2?family=Archivo:wght@600;700;800&family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@500;700&display=swap"
    )

    audio_tag = ""
    if audio_path:
        audio_tag = (
            f'<audio id="bgm" data-start="0" data-duration="{dur:.1f}" '
            f'data-volume="0.85" src="{html.escape(audio_path)}"></audio>'
        )

    swiss_bar = ""
    if theme.id == "swiss":
        swiss_bar = (
            f'<div style="position:absolute; top:0; left:0; width:100%; height:18px; '
            f'background:{accent_color}; z-index:100;"></div>'
        )

    terminal_prompt_prefix = "$ " if theme.id == "terminal" else ""
    safe_handle = (storyboard.project_name.split("/")[0] if "/" in storyboard.project_name else "engineering").lower()
    radius_lg = 0 if theme.id in ("terminal", "swiss", "blueprint") else 22
    radius_sm = 0 if theme.id in ("terminal", "swiss", "blueprint") else 10

    # Localized UI copy (strictly matching storyboard.language, zero banned CTAs)
    tagline_text = "ARCHITECTURE BREAKDOWN" if lang_is_en else "DESGLOSE DE ARQUITECTURA"
    audio_label = "AUDIO ON" if lang_is_en else "AUDIO ACTIVO"
    footer_note = "WATCH FULL BREAKDOWN" if lang_is_en else "VER DESGLOSE COMPLETO"
    act1_badge_prefix = "CASE STUDY" if lang_is_en else "CASO TÉCNICO"
    act1_hint_text = "NEXT: ARCHITECTURE STEPS →" if lang_is_en else "SIGUIENTE: PASOS DE ARQUITECTURA →"
    step_word = "STEP" if lang_is_en else "PASO"
    act3_subtitle = "Observed Repository Telemetry" if lang_is_en else "Telemetría Observada del Repositorio"
    verified_badge = "✓ FROM REPO INPUTS" if lang_is_en else "✓ SEGÚN DATOS DEL REPO"
    outro_badge = "TECHNICAL SHOWCASE" if lang_is_en else "SHOWCASE TÉCNICO"
    outro_cta = (
        "Read the full architecture notes in the post"
        if lang_is_en
        else "Leé el desglose completo en el post"
    )

    def _render_step_card(idx: int, step: Dict[str, str]) -> str:
        tag = html.escape(step.get("tag", "DECISION" if lang_is_en else "DECISIÓN"))
        name = html.escape(step.get("name", ""))
        desc = html.escape(step.get("desc", ""))
        step_num = html.escape(step.get("step", f"{idx + 1:02d}"))
        return f"""
          <div class="step-hero-card" id="step-card-{idx}">
            <div class="step-window-bar">
              <span class="step-pill display-font">{step_word} {step_num} / 03</span>
              <span class="step-card-category display-font">{tag}</span>
            </div>
            <h2 class="step-card-title display-font">{name}</h2>
            <p class="step-card-desc body-font">{desc}</p>
            <div class="step-card-footer display-font">
              <span>{html.escape(storyboard.project_name)}</span>
              <span>{step_num} / 03</span>
            </div>
          </div>"""

    step_cards_html = "\n".join(
        _render_step_card(i, storyboard.architecture_steps[i])
        for i in range(3)
    )

    return f"""<!doctype html>
<html lang="{html_lang}">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=1080, height=1350" />
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="{html.escape(fonts_url)}" rel="stylesheet">
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
    <style>
      * {{
        margin: 0;
        padding: 0;
        box-sizing: border-box;
      }}
      html, body {{
        margin: 0;
        width: 1080px;
        height: 1350px;
        overflow: hidden;
        background: {bg_color};
        color: {ink_color};
        font-family: {body_font};
        -webkit-font-smoothing: antialiased;
      }}
      #root {{
        width: 1080px;
        height: 1350px;
        position: relative;
        overflow: hidden;
        background: {bg_color};
      }}
      .grid-layer {{
        position: absolute;
        inset: 0;
        background-image: radial-gradient({rule_color} 1.4px, transparent 1.4px);
        background-size: 36px 36px;
        opacity: {"0.45" if is_dark else "0.55"};
        pointer-events: none;
        z-index: 1;
      }}
      .chrome-top {{
        position: absolute;
        top: 0;
        left: 0;
        width: 1080px;
        padding: 32px 48px 0;
        z-index: 50;
        display: flex;
        flex-direction: column;
        gap: 18px;
      }}
      .stories-progress {{
        display: flex;
        gap: 8px;
        width: 100%;
      }}
      .progress-track {{
        flex: 1;
        height: 4px;
        background: {track_bg};
        border-radius: 9999px;
        overflow: hidden;
      }}
      .progress-fill {{
        height: 100%;
        width: 100%;
        background: {accent_color};
        transform-origin: left center;
        transform: scaleX(0);
      }}
      .header-bar {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        width: 100%;
      }}
      .user-badge {{
        display: flex;
        align-items: center;
        gap: 14px;
      }}
      .avatar {{
        width: 44px;
        height: 44px;
        border-radius: {radius_sm}px;
        background: {accent_color};
        display: flex;
        align-items: center;
        justify-content: center;
        font-weight: 800;
        font-size: 20px;
        color: {pill_text_color};
      }}
      .meta {{
        display: flex;
        flex-direction: column;
        gap: 2px;
      }}
      .handle {{
        font-size: 19px;
        font-weight: 700;
        color: {ink_color};
        letter-spacing: -0.01em;
      }}
      .tagline {{
        font-size: 13px;
        font-weight: 700;
        color: {accent_color};
        letter-spacing: 0.1em;
        text-transform: uppercase;
      }}
      .sound-pill {{
        display: flex;
        align-items: center;
        gap: 8px;
        background: {chrome_surface};
        border: 1px solid {chrome_border};
        padding: 6px 14px;
        border-radius: 9999px;
        font-size: 12px;
        font-weight: 700;
        color: {ink_soft};
      }}
      .sound-bars {{
        display: flex;
        align-items: flex-end;
        gap: 3px;
        height: 14px;
      }}
      .sound-bar {{
        width: 3px;
        background: {accent_color};
        border-radius: 2px;
      }}
      .sound-bar:nth-child(1) {{ height: 8px; }}
      .sound-bar:nth-child(2) {{ height: 14px; }}
      .sound-bar:nth-child(3) {{ height: 10px; }}
      .chrome-bottom {{
        position: absolute;
        bottom: 0;
        left: 0;
        width: 1080px;
        padding: 0 48px 30px;
        z-index: 50;
        display: flex;
        align-items: center;
        justify-content: space-between;
      }}
      .tags-row {{
        display: flex;
        gap: 14px;
      }}
      .tag-item {{
        font-size: 14px;
        font-weight: 600;
        color: {ink_soft};
      }}
      .footer-pill {{
        font-size: 13px;
        font-weight: 700;
        color: {accent_color};
        background: {chrome_surface};
        border: 1px solid {chrome_border};
        padding: 6px 14px;
        border-radius: 9999px;
        letter-spacing: 0.06em;
      }}
      .scene {{
        position: absolute;
        inset: 0;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        padding: 140px 60px 100px;
        z-index: 10;
      }}
      .display-font {{ font-family: {display_font}; }}
      .body-font {{ font-family: {body_font}; }}
      .badge-pill {{
        display: inline-flex;
        align-items: center;
        gap: 10px;
        background: {badge_bg};
        border: 1px solid {accent_color};
        color: {accent_color};
        padding: 8px 22px;
        border-radius: {radius_sm}px;
        font-size: 15px;
        font-weight: 800;
        letter-spacing: 0.12em;
        text-transform: uppercase;
        margin-bottom: 26px;
      }}
      .title {{
        font-size: 56px;
        font-weight: 800;
        letter-spacing: -0.035em;
        line-height: 1.12;
        text-align: center;
        max-width: 960px;
        color: {ink_color};
      }}
      .callout-card {{
        width: 960px;
        background: {card_bg};
        border: 1px solid {card_border};
        border-radius: {radius_lg}px;
        padding: 36px 44px;
        margin-top: 38px;
        box-shadow: {card_shadow};
        display: flex;
        flex-direction: column;
        gap: 12px;
      }}
      .callout-tag {{
        font-size: 15px;
        font-weight: 800;
        color: {accent_color};
        letter-spacing: 0.12em;
        text-transform: uppercase;
      }}
      .callout-body {{
        font-size: 26px;
        color: {ink_color};
        line-height: 1.45;
        font-weight: 500;
      }}
      .next-hint {{
        margin-top: 34px;
        font-size: 15px;
        font-weight: 700;
        color: {accent_color};
        letter-spacing: 0.1em;
        text-transform: uppercase;
      }}
      .act-header {{
        display: flex;
        flex-direction: column;
        align-items: center;
        margin-bottom: 24px;
      }}
      .eyebrow {{
        font-size: 17px;
        font-weight: 700;
        letter-spacing: 0.14em;
        text-transform: uppercase;
        color: {accent_color};
        margin-bottom: 14px;
      }}
      .step-progress-row {{
        display: flex;
        align-items: center;
        gap: 14px;
      }}
      .step-dot {{
        width: 44px;
        height: 44px;
        border-radius: {radius_sm}px;
        border: 2px solid {rule_color};
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 16px;
        font-weight: 800;
        color: {ink_soft};
        background: {card_bg};
      }}
      .step-line {{
        width: 48px;
        height: 2px;
        background: {rule_color};
      }}
      .step-stage {{
        position: relative;
        width: 960px;
        height: 680px;
      }}
      .step-hero-card {{
        position: absolute;
        inset: 0;
        background: {card_bg};
        border: 1px solid {card_border};
        border-radius: {radius_lg}px;
        padding: 48px 52px;
        display: flex;
        flex-direction: column;
        box-shadow: {card_shadow};
        opacity: 0;
        transform: translateY(30px);
      }}
      .step-window-bar {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        border-bottom: 1px solid {rule_color};
        padding-bottom: 20px;
        margin-bottom: 34px;
      }}
      .step-pill {{
        background: {accent_color};
        color: {pill_text_color};
        font-size: 15px;
        font-weight: 800;
        padding: 6px 16px;
        border-radius: {radius_sm}px;
        letter-spacing: 0.08em;
      }}
      .step-card-category {{
        font-size: 16px;
        font-weight: 700;
        color: {accent_color};
        letter-spacing: 0.12em;
        text-transform: uppercase;
      }}
      .step-card-title {{
        font-size: 46px;
        font-weight: 800;
        color: {ink_color};
        line-height: 1.16;
        letter-spacing: -0.03em;
        margin-bottom: 22px;
      }}
      .step-card-desc {{
        font-size: 27px;
        font-weight: 400;
        color: {ink_soft};
        line-height: 1.5;
      }}
      .step-card-footer {{
        margin-top: auto;
        background: {inset_bg};
        border: 1px solid {rule_color};
        border-radius: {radius_sm}px;
        padding: 18px 24px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        font-size: 16px;
        font-weight: 700;
        color: {ink_soft};
      }}
      .metrics-container {{
        display: flex;
        flex-direction: column;
        gap: 20px;
        width: 960px;
        margin-top: 30px;
      }}
      .metric-hero-full {{
        background: {card_bg};
        border: 1px solid {card_border};
        border-radius: {radius_lg}px;
        padding: 36px 44px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 28px;
        box-shadow: {card_shadow};
      }}
      .metric-hero-val {{
        font-size: 72px;
        font-weight: 900;
        color: {accent_color};
        line-height: 1;
        letter-spacing: -0.04em;
        flex-shrink: 0;
      }}
      .metric-hero-meta {{
        display: flex;
        flex-direction: column;
        gap: 8px;
        text-align: right;
        max-width: 520px;
      }}
      .metric-hero-label {{
        font-size: 22px;
        font-weight: 600;
        color: {ink_color};
        line-height: 1.35;
      }}
      .metric-badge-verified {{
        font-size: 13px;
        font-weight: 800;
        color: {accent_color};
        letter-spacing: 0.1em;
        text-transform: uppercase;
      }}
      .metrics-grid-duo {{
        display: flex;
        gap: 20px;
        width: 100%;
      }}
      .metric-card-half {{
        flex: 1;
        background: {card_bg};
        border: 1px solid {card_border};
        border-radius: {radius_lg}px;
        padding: 34px 28px;
        text-align: center;
        box-shadow: {card_shadow};
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        gap: 12px;
      }}
      .metric-val-half {{
        font-size: 52px;
        font-weight: 800;
        color: {accent_color};
        letter-spacing: -0.03em;
        line-height: 1.05;
      }}
      .metric-lbl-half {{
        font-size: 19px;
        font-weight: 500;
        color: {ink_soft};
        line-height: 1.4;
      }}
      .outro-card {{
        width: 960px;
        background: {card_bg};
        border: 1px solid {card_border};
        border-radius: {radius_lg}px;
        padding: 58px 52px;
        display: flex;
        flex-direction: column;
        align-items: center;
        text-align: center;
        box-shadow: {card_shadow};
      }}
      .outro-badge {{
        background: {badge_bg};
        border: 1px solid {accent_color};
        color: {accent_color};
        padding: 6px 18px;
        border-radius: {radius_sm}px;
        font-size: 14px;
        font-weight: 800;
        letter-spacing: 0.12em;
        margin-bottom: 24px;
      }}
      .outro-title {{
        font-size: 52px;
        font-weight: 800;
        letter-spacing: -0.035em;
        line-height: 1.12;
        margin-bottom: 18px;
        color: {ink_color};
      }}
      .outro-takeaway {{
        font-size: 24px;
        font-weight: 400;
        color: {ink_soft};
        line-height: 1.5;
        max-width: 820px;
        margin-bottom: 32px;
      }}
      .outro-repo-pill {{
        display: inline-flex;
        align-items: center;
        gap: 10px;
        background: {inset_bg};
        border: 1px solid {accent_color};
        padding: 16px 34px;
        border-radius: {radius_sm}px;
        font-size: 21px;
        font-weight: 700;
        color: {accent_color};
      }}
      .outro-cta-hint {{
        margin-top: 26px;
        font-size: 17px;
        font-weight: 600;
        color: {ink_soft};
      }}
    </style>
  </head>
  <body>
    <div
      id="root"
      data-composition-id="main"
      data-start="0"
      data-duration="{dur:.1f}"
      data-width="1080"
      data-height="1350"
    >
      <div class="grid-layer"></div>
      {swiss_bar}
      {audio_tag}

      <div class="chrome-top">
        <div class="stories-progress">
          <div class="progress-track"><div class="progress-fill" id="prog-0"></div></div>
          <div class="progress-track"><div class="progress-fill" id="prog-1"></div></div>
          <div class="progress-track"><div class="progress-fill" id="prog-2"></div></div>
          <div class="progress-track"><div class="progress-fill" id="prog-3"></div></div>
        </div>
        <div class="header-bar">
          <div class="user-badge">
            <div class="avatar display-font">&gt;_</div>
            <div class="meta">
              <span class="handle display-font">@{html.escape(safe_handle)}</span>
              <span class="tagline body-font">{tagline_text}</span>
            </div>
          </div>
          <div class="sound-pill">
            <div class="sound-bars">
              <div class="sound-bar"></div>
              <div class="sound-bar"></div>
              <div class="sound-bar"></div>
            </div>
            <span class="display-font">{audio_label}</span>
          </div>
        </div>
      </div>

      <div class="chrome-bottom">
        <div class="tags-row display-font">
          <span class="tag-item">#SystemDesign</span>
          <span class="tag-item">#Engineering</span>
        </div>
        <div class="footer-pill display-font">{footer_note}</div>
      </div>

      <div class="clip scene" id="act1" data-start="0" data-duration="{t_act1_dur:.2f}" data-track-index="0">
        <div class="badge-pill display-font" id="act1-badge">
          {act1_badge_prefix} // {html.escape(storyboard.project_name.upper())}
        </div>
        <h1 class="title display-font" id="act1-title">
          {terminal_prompt_prefix}{html.escape(storyboard.headline)}
        </h1>
        <div class="callout-card" id="act1-card">
          <div class="callout-tag display-font">{html.escape(storyboard.problem_title)}</div>
          <p class="callout-body body-font">{html.escape(storyboard.problem_detail)}</p>
        </div>
        <div class="next-hint display-font" id="act1-hint">{act1_hint_text}</div>
      </div>

      <div class="clip scene" id="act2" data-start="{t_act2_start:.2f}" data-duration="{t_act2_dur:.2f}" data-track-index="0">
        <div class="act-header" id="act2-header">
          <div class="eyebrow display-font" id="act2-eyebrow">{html.escape(storyboard.decision_title)}</div>
          <div class="step-progress-row display-font" id="act2-progress">
            <span class="step-dot" id="dot-0">01</span>
            <span class="step-line"></span>
            <span class="step-dot" id="dot-1">02</span>
            <span class="step-line"></span>
            <span class="step-dot" id="dot-2">03</span>
          </div>
        </div>
        <div class="step-stage">
          {step_cards_html}
        </div>
      </div>

      <div class="clip scene" id="act3" data-start="{t_act3_start:.2f}" data-duration="{t_act3_dur:.2f}" data-track-index="0">
        <div class="eyebrow display-font" id="act3-eyebrow">{html.escape(storyboard.impact_title)}</div>
        <h2 class="title display-font" id="act3-title" style="font-size: 46px;">{act3_subtitle}</h2>
        <div class="metrics-container" id="act3-metrics">
          <div class="metric-hero-full" id="metric-0">
            <div class="metric-hero-val display-font">{html.escape(storyboard.metrics[0]['value'])}</div>
            <div class="metric-hero-meta">
              <div class="metric-hero-label body-font">{html.escape(storyboard.metrics[0]['label'])}</div>
              <span class="metric-badge-verified display-font">{verified_badge}</span>
            </div>
          </div>
          <div class="metrics-grid-duo">
            <div class="metric-card-half" id="metric-1">
              <div class="metric-val-half display-font">{html.escape(storyboard.metrics[1]['value'])}</div>
              <div class="metric-lbl-half body-font">{html.escape(storyboard.metrics[1]['label'])}</div>
            </div>
            <div class="metric-card-half" id="metric-2">
              <div class="metric-val-half display-font">{html.escape(storyboard.metrics[2]['value'])}</div>
              <div class="metric-lbl-half body-font">{html.escape(storyboard.metrics[2]['label'])}</div>
            </div>
          </div>
        </div>
      </div>

      <div class="clip scene" id="act4" data-start="{t_act4_start:.2f}" data-duration="{t_act4_dur:.2f}" data-track-index="0">
        <div class="outro-card" id="act4-card">
          <div class="outro-badge display-font">{outro_badge}</div>
          <h1 class="outro-title display-font" id="act4-title">{html.escape(storyboard.project_name)}</h1>
          <p class="outro-takeaway body-font" id="act4-sub">{html.escape(storyboard.takeaway)}</p>
          <div class="outro-repo-pill display-font" id="act4-cta">
            <span>{html.escape(storyboard.repo_url)}</span>
          </div>
          <div class="outro-cta-hint body-font">{outro_cta}</div>
        </div>
      </div>
    </div>

    <script>
      window.__timelines = window.__timelines || {{}};
      const tl = gsap.timeline({{ paused: true }});

      tl.fromTo("#prog-0", {{ scaleX: 0 }}, {{ scaleX: 1, duration: {t_act1_dur:.2f}, ease: "none" }}, 0);
      tl.fromTo("#prog-1", {{ scaleX: 0 }}, {{ scaleX: 1, duration: {t_act2_dur:.2f}, ease: "none" }}, {t_act2_start:.2f});
      tl.fromTo("#prog-2", {{ scaleX: 0 }}, {{ scaleX: 1, duration: {t_act3_dur:.2f}, ease: "none" }}, {t_act3_start:.2f});
      tl.fromTo("#prog-3", {{ scaleX: 0 }}, {{ scaleX: 1, duration: {t_act4_dur:.2f}, ease: "none" }}, {t_act4_start:.2f});

      tl.fromTo("#act1-badge", {{ opacity: 0, y: -18, scale: 0.94 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.45, ease: "power3.out" }}, {0.15 * scale:.2f});
      tl.fromTo("#act1-title", {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: 0.6, ease: "power4.out" }}, {0.35 * scale:.2f});
      tl.fromTo("#act1-card", {{ opacity: 0, y: 22, scale: 0.97 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.5, ease: "power3.out" }}, {0.6 * scale:.2f});
      tl.fromTo("#act1-hint", {{ opacity: 0, y: 12 }}, {{ opacity: 1, y: 0, duration: 0.4, ease: "power2.out" }}, {1.0 * scale:.2f});
      tl.to("#act1", {{ opacity: 0, y: -22, duration: 0.35, ease: "power2.in" }}, {t_act1_out:.2f});

      tl.fromTo("#act2-header", {{ opacity: 0, y: -12 }}, {{ opacity: 1, y: 0, duration: 0.45, ease: "power2.out" }}, {t_act2_start + 0.1 * scale:.2f});

      tl.to("#dot-0", {{ backgroundColor: "{accent_color}", color: "{pill_text_color}", borderColor: "{accent_color}", scale: 1.12, duration: 0.3 }}, {t_step0_in - 0.1 * scale:.2f});
      tl.fromTo("#step-card-0", {{ opacity: 0, y: 30, scale: 0.97 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.45, ease: "power3.out" }}, {t_step0_in:.2f});
      tl.to("#step-card-0", {{ opacity: 0, y: -22, scale: 0.98, duration: 0.3, ease: "power2.in" }}, {t_step0_out:.2f});
      tl.to("#dot-0", {{ opacity: 0.55, scale: 1.0, duration: 0.3 }}, {t_step0_out:.2f});

      tl.to("#dot-1", {{ backgroundColor: "{accent_color}", color: "{pill_text_color}", borderColor: "{accent_color}", scale: 1.12, duration: 0.3 }}, {t_step1_in - 0.1 * scale:.2f});
      tl.fromTo("#step-card-1", {{ opacity: 0, y: 30, scale: 0.97 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.45, ease: "power3.out" }}, {t_step1_in:.2f});
      tl.to("#step-card-1", {{ opacity: 0, y: -22, scale: 0.98, duration: 0.3, ease: "power2.in" }}, {t_step1_out:.2f});
      tl.to("#dot-1", {{ opacity: 0.55, scale: 1.0, duration: 0.3 }}, {t_step1_out:.2f});

      tl.to("#dot-2", {{ backgroundColor: "{accent_color}", color: "{pill_text_color}", borderColor: "{accent_color}", scale: 1.12, duration: 0.3 }}, {t_step2_in - 0.1 * scale:.2f});
      tl.fromTo("#step-card-2", {{ opacity: 0, y: 30, scale: 0.97 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.45, ease: "power3.out" }}, {t_step2_in:.2f});
      tl.to("#step-card-2", {{ opacity: 0, y: -22, scale: 0.98, duration: 0.3, ease: "power2.in" }}, {t_step2_out:.2f});
      tl.to("#dot-2", {{ opacity: 0.55, scale: 1.0, duration: 0.3 }}, {t_step2_out:.2f});

      tl.to("#act2", {{ opacity: 0, duration: 0.3, ease: "power2.in" }}, {t_act2_out:.2f});

      tl.fromTo("#act3-eyebrow", {{ opacity: 0, y: -12 }}, {{ opacity: 1, y: 0, duration: 0.45, ease: "power2.out" }}, {t_act3_start + 0.1 * scale:.2f});
      tl.fromTo("#act3-title", {{ opacity: 0, y: 18 }}, {{ opacity: 1, y: 0, duration: 0.5, ease: "power3.out" }}, {t_act3_start + 0.25 * scale:.2f});
      tl.fromTo("#metric-0", {{ opacity: 0, scale: 0.92, y: 26 }}, {{ opacity: 1, scale: 1, y: 0, duration: 0.5, ease: "power3.out" }}, {t_m0:.2f});
      tl.fromTo("#metric-1", {{ opacity: 0, scale: 0.92, y: 22 }}, {{ opacity: 1, scale: 1, y: 0, duration: 0.45, ease: "power3.out" }}, {t_m1:.2f});
      tl.fromTo("#metric-2", {{ opacity: 0, scale: 0.92, y: 22 }}, {{ opacity: 1, scale: 1, y: 0, duration: 0.45, ease: "power3.out" }}, {t_m2:.2f});
      tl.to("#act3", {{ opacity: 0, duration: 0.3, ease: "power2.in" }}, {t_act3_out:.2f});

      tl.fromTo("#act4-card", {{ opacity: 0, scale: 0.94, y: 30 }}, {{ opacity: 1, scale: 1, y: 0, duration: 0.65, ease: "power3.out" }}, {t_act4_start + 0.2 * scale:.2f});
      tl.fromTo("#act4-cta", {{ opacity: 0, scale: 0.96 }}, {{ opacity: 1, scale: 1, duration: 0.45, ease: "power2.out" }}, {t_act4_start + 0.65 * scale:.2f});

      window.__timelines["main"] = tl;
      tl.seek(0);
    </script>
  </body>
</html>
"""


def _resolve_hyperframes_command(output_path: str) -> List[str]:
    """Prefer globally installed hyperframes binary over npx fallback."""
    hf_bin = shutil.which("hyperframes")
    if hf_bin:
        return [hf_bin, "render", "--output", output_path]
    return ["npx", "--no-install", "hyperframes", "render", "--output", output_path]


def _is_non_empty_file(path: str) -> bool:
    return bool(path) and os.path.exists(path) and os.path.getsize(path) > 0


def generate_technical_video(
    project_name: str,
    commits: Optional[List[str]] = None,
    carousel_script: Optional[str] = None,
    post_text: Optional[str] = None,
    theme_id: Optional[str] = None,
    index_offset: int = 0,
    language: str = "es",
    output_dir: Optional[str] = None,
    duration: float = 24.0,
) -> Dict[str, Any]:
    """Generate, validate, and render a technical MP4 video with a baked frame-0 poster."""
    result: Dict[str, Any] = {
        "success": False,
        "video_path": None,
        "poster_path": None,
        "video_bytes": None,
        "poster_bytes": None,
        "theme_name": None,
        "theme_id": None,
        "duration": duration,
        "error": None,
    }

    if theme_id:
        theme = get_system_by_id(theme_id)
    else:
        theme = get_next_rotating_theme(context_key=project_name, index_offset=index_offset)

    result["theme_name"] = theme.name
    result["theme_id"] = theme.id

    storyboard = extract_technical_storyboard(
        project_name=project_name,
        commits=commits,
        carousel_script=carousel_script,
        post_text=post_text,
        language=language,
        theme_id=theme.id,
    )

    safe_name = re.sub(r"[^\w\-]", "_", project_name)
    base_dir = output_dir or os.path.join("data", "videos", f"{safe_name}_{theme.id}")
    comp_dir = os.path.join(base_dir, "composition")
    assets_dir = os.path.join(comp_dir, "assets")
    music_dir = os.path.join(assets_dir, "music")
    os.makedirs(music_dir, exist_ok=True)

    audio_rel_path = None
    music_source = os.path.join(
        ".agents",
        "skills",
        "brag",
        "assets",
        "music",
        "happy-beats-business-moves-vol-1-by-ende-dot-app.mp3",
    )
    if os.path.exists(music_source):
        try:
            target_music = os.path.join(music_dir, "bgm.mp3")
            shutil.copy2(music_source, target_music)
            audio_rel_path = "assets/music/bgm.mp3"
        except Exception as e:
            print(f"[WARN] Could not copy background audio track for video: {e}")

    html_content = generate_video_composition_html(
        storyboard=storyboard,
        theme=theme,
        audio_path=audio_rel_path,
        duration=duration,
    )
    with open(os.path.join(comp_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html_content)

    hyperframes_json = {
        "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
        "authoringSkill": "brag",
    }
    with open(os.path.join(comp_dir, "hyperframes.json"), "w", encoding="utf-8") as f:
        json.dump(hyperframes_json, f, indent=2)

    mp4_target = os.path.abspath(os.path.join(base_dir, "video.mp4"))
    poster_target = os.path.abspath(os.path.join(base_dir, "poster.jpg"))
    raw_mp4_target = os.path.abspath(os.path.join(base_dir, "raw_video.mp4"))

    render_cmd = _resolve_hyperframes_command(raw_mp4_target)
    try:
        render_proc = subprocess.run(
            render_cmd,
            cwd=comp_dir,
            capture_output=True,
            text=True,
            timeout=180,
            shell=(sys.platform == "win32"),
        )
        if render_proc.returncode != 0 or not _is_non_empty_file(raw_mp4_target):
            err_msg = render_proc.stderr or render_proc.stdout or "Unknown hyperframes render failure"
            result["error"] = f"Fallo al renderizar video con Hyperframes: {err_msg[:400]}"
            print(f"[WARN] {result['error']}")
            return result
    except FileNotFoundError:
        result["error"] = "hyperframes/npx no encontrado en el PATH del sistema."
        print(f"[WARN] {result['error']}")
        return result
    except subprocess.TimeoutExpired:
        result["error"] = "Timeout excedido durante el renderizado de Hyperframes."
        print(f"[WARN] {result['error']}")
        return result
    except Exception as e:
        result["error"] = f"Excepción durante renderizado de video: {e}"
        print(f"[WARN] {result['error']}")
        return result

    # Extract keyframe poster at ~3.0s and bake into frame 0 with strict exit-code checks
    poster_ok = False
    bake_ok = False
    try:
        extract_cmd = [
            "ffmpeg", "-y", "-ss", "3.0", "-i", raw_mp4_target,
            "-frames:v", "1", "-q:v", "2", poster_target,
        ]
        extract_proc = subprocess.run(
            extract_cmd,
            capture_output=True,
            text=True,
            timeout=30,
            shell=(sys.platform == "win32"),
        )
        poster_ok = extract_proc.returncode == 0 and _is_non_empty_file(poster_target)

        if poster_ok:
            bake_cmd = [
                "ffmpeg", "-y", "-i", raw_mp4_target, "-i", poster_target,
                "-filter_complex", "[0:v][1:v]overlay=0:0:enable='eq(n,0)'[v]",
                "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-crf", "18",
                "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "copy",
                "-movflags", "+faststart", mp4_target,
            ]
            bake_proc = subprocess.run(
                bake_cmd,
                capture_output=True,
                text=True,
                timeout=60,
                shell=(sys.platform == "win32"),
            )
            bake_ok = bake_proc.returncode == 0 and _is_non_empty_file(mp4_target)
            if not bake_ok:
                err_tail = (bake_proc.stderr or bake_proc.stdout or "")[:240]
                print(f"[WARN] ffmpeg poster bake failed (rc={bake_proc.returncode}): {err_tail}")
                if os.path.exists(mp4_target):
                    os.remove(mp4_target)
                shutil.copy2(raw_mp4_target, mp4_target)
        else:
            err_tail = (extract_proc.stderr or extract_proc.stdout or "")[:240]
            print(f"[WARN] ffmpeg poster extract failed (rc={extract_proc.returncode}): {err_tail}")
            shutil.copy2(raw_mp4_target, mp4_target)
    except Exception as e:
        print(f"[WARN] ffmpeg poster step failed: {e}. Falling back to raw video.")
        if os.path.exists(mp4_target) and not _is_non_empty_file(mp4_target):
            os.remove(mp4_target)
        if not os.path.exists(mp4_target) and _is_non_empty_file(raw_mp4_target):
            shutil.copy2(raw_mp4_target, mp4_target)

    final_video = mp4_target if _is_non_empty_file(mp4_target) else raw_mp4_target
    if _is_non_empty_file(final_video):
        with open(final_video, "rb") as f:
            result["video_bytes"] = f.read()
        result["video_path"] = final_video
        result["success"] = True
    else:
        result["error"] = "No valid non-empty MP4 file produced."

    if poster_ok and _is_non_empty_file(poster_target):
        with open(poster_target, "rb") as f:
            result["poster_bytes"] = f.read()
        result["poster_path"] = poster_target

    return result
