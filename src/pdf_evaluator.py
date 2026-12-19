"""Módulo de Control de Calidad (QC) en dos capas para Carruseles PDF Nativos.
Capa 1: Inspección estructural determinística con PyMuPDF (0 tokens, fail-fast).
Capa 2: Auditoría visual y estética multimodal (LLM-as-a-Judge, multiproveedor).
"""

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple
try:
    import pymupdf as fitz
except ImportError:
    import fitz

try:
    from google import genai  # noqa: F401  (sólo para detectar disponibilidad)
    GENAI_AVAILABLE = True
except ImportError:
    GENAI_AVAILABLE = False

from src.llm_client import (
    PROVIDER_API_KEY_ENV,
    detect_provider,
    extract_json_object,
    generate_llm_vision,
)


FORBIDDEN_PLACEHOLDERS = [
    "reallygreatsite.com",
    "really great site",
    "lorem ipsum",
    "dolor sit amet",
    "yourwebsite.com",
    "sample text",
    "placeholder",
]

VISUAL_AUDIT_SYSTEM_PROMPT = """
Sos un Director de Arte y Lead Design Engineer con el estándar de calidad de Emil Kowalski (Vercel, Linear) y las directrices de UI UX Pro Max.
Tu tarea es auditar visualmente un carrusel de diapositivas de LinkedIn examinando rigurosamente TODAS las imágenes provistas.

CÓMO EVALUAR (leer antes que la rúbrica):
- Juzgá SÓLO lo que ves en las imágenes. No infieras defectos a partir de lo que suele fallar en este tipo de piezas.
- Para bajar un criterio de 5.0 tenés que poder decir EN QUÉ LÁMINA y EN QUÉ ZONA está el problema. Si no podés señalarlo, el criterio vale 5.0.
- Un diseño correcto DEBE puntuar 5.0. La escala no está centrada en 3: reservá los puntajes bajos para defectos que un lector notaría al deslizar en el teléfono.
- Estas láminas NO usan tarjetas ni contenedores: el diseño se sostiene con jerarquía tipográfica sobre un fondo sólido. La ausencia de cajas es la decisión de diseño, no una omisión.
- El carrusel usa uno de seis sistemas —editorial en papel (`editorial`), terminal monoespaciada (`terminal`), grilla suiza (`swiss`), plano técnico CAD (`blueprint`), monografía académica (`monograph`) o dark técnico minimalista (`linear`)— y cada tipo de lámina se compone distinto: una cifra ocupa media lámina, una lista va numerada o con reglas, `monograph` usa un recuadro LaTeX intencional para teoremas/pruebas y `blueprint` usa grilla CAD y marcos finos para métricas. Que las láminas no compartan estructura, o que esos dos sistemas incluyan sus marcos característicos, es intencional.
- Distinguí un defecto real de una decisión de diseño que no compartís. Sólo lo primero baja el puntaje.

RÚBRICA DE EVALUACIÓN VISUAL Y DE INGENIERÍA:
1. **Respiración Visual y Safe Zones (CRÍTICO - Emil Kowalski Craft)**:
   - ¿El contenido respira con elegancia o se ve apretado/hacinado?
   - ¿Hay texto pegado o invadiendo el pie de página ("Deslizá ➔") o el encabezado?
   - El contenido debe ocupar entre el 65% y el 75% del alto útil, dejando márgenes seguros y limpios.
2. **Coherencia Cromática del Lienzo (CRÍTICO - UI UX Pro Max)**:
   - ¿Todas las diapositivas del carrusel comparten el MISMO color de fondo y atmósfera visual?
   - PROHIBIDO saltar de fondo blanco a rosa, durazno o azul entre láminas de la misma publicación.
   - Contraste accesible WCAG mínimo 4.5:1 en todos los textos sobre el fondo.
3. **Jerarquía Tipográfica y Sutileza de Materiales**:
   - Título dominante con tracking negativo compacto (-0.03em a -0.04em) e interlineado ceñido.
   - Distinción nítida entre Título > Párrafo contextual > Viñetas técnicas.
   - El peso y el tamaño hacen la jerarquía, no los contenedores: título dominante, bajada secundaria, detalle terciario.
4. **Autonomía del Contenido y Copywriting (Micro-ensayo Autosuficiente)**:
   - ¿El carrusel habla por sí solo? ¿Las láminas ofrecen contexto y sustancia técnica real o parecen notas telegráficas de una charla oral?
   - ¿Cumple el principio de Copywriting de UNA SOLA IDEA CENTRAL por lámina, con progresión lógica: síntoma -> puente arquitectónico -> decisiones -> trade-off?
   - ¿La portada tiene un gancho claro de alto valor y la lámina de cierre una llamada a la acción constructiva para el debate técnico?
5. **Ausencia de Marcos Toscos y Cuadros de Color (CRÍTICO - Craft Emil Kowalski)**:
   - ¿Aparece algún marco grueso, recuadro de color saturado tipo alerta o contenedor decorativo alrededor del texto?
   - El diseño es sin cajas: reglas finas, bloques de color plano y tipografía. Eso puntúa 5.0. Bajá el criterio sólo si ves un contenedor decorativo, indicando en qué lámina está.
6. **Consistencia del Sistema de Diseño**:
   - ¿Todas las láminas comparten la misma familia tipográfica, paleta y tratamiento de la cabecera y el pie?
   - Variar la composición entre láminas es correcto; variar el sistema dentro del mismo carrusel no lo es.

7. **Cajas Vacías o Contenedores sin Contenido (CRÍTICO - TOLERANCIA CERO)**:
   - ¿Alguna lámina muestra un bloque de color o contenedor rectangular SIN texto adentro?
   - Un rectángulo de fondo distinto al lienzo, sin una sola palabra dentro, es un defecto de render, no una decisión de diseño: delata un contenedor que se dibujó sin contenido.
   - Revisá especialmente la portada y la lámina de cierre, donde el guion suele traer sólo un título.
   - Si ves una caja con fondo propio y sin una sola palabra adentro, indicá el número de lámina: score <= 2.5 en este criterio. Una lámina cuyo título va solo, sin ninguna caja dibujada, es correcta y puntúa 5.0.

8. **Limpieza del Lienzo y Ausencia Total de Sombras/Cajas Parásitas (TOLERANCIA CERO)**:
   - Buscá cortes visibles del fondo: un rectángulo que no corresponda a ningún elemento de la composición, o un halo difuso alrededor del texto.
   - Los bloques de color plano que sostienen una cifra o cruzan el borde superior son parte del sistema, no artefactos.
   - Reportá este defecto SÓLO si podés indicar la lámina y describir dónde empieza y termina el corte. Si no podés localizarlo, este criterio vale 5.0.
   - Las líneas finas del encabezado y del pie de página son separadores del diseño, no artefactos.

Responde ÚNICAMENTE con un JSON válido con la siguiente estructura exacta:
{
  "passed": true,
  "overall_score": 4.9,
  "criteria": {
    "breathing_room_and_safe_zones": {
      "score": 5.0,
      "feedback": "Justificación específica..."
    },
    "canvas_color_cohesion": {
      "score": 5.0,
      "feedback": "..."
    },
    "typography_and_materials": {
      "score": 4.8,
      "feedback": "..."
    },
    "content_autonomy": {
      "score": 4.9,
      "feedback": "..."
    }
  },
  "summary": "Resumen ejecutivo del veredicto visual y craft.",
  "issues_detected": [],
  "needs_repair": false,
  "suggested_repair": null
}
"""


def find_empty_containers(page) -> List[str]:
    """Detecta tarjetas o contenedores rellenos que no tengan texto adentro.

    Un rectángulo con fondo propio y sin una sola palabra dentro no es una decisión
    de diseño: es un contenedor que se dibujó sin contenido. Ni el conteo de palabras
    por página ni el juez visual lo detectaban, porque la página en conjunto sí tenía
    texto y la rúbrica no miraba geometría.

    Los umbrales van en fracción de página para no depender del tamaño del lienzo.
    """
    w, h = page.rect.width, page.rect.height
    if w <= 0 or h <= 0:
        return []

    text_rects = [fitz.Rect(b[:4]) for b in page.get_text("blocks") if b[4].strip()]

    hallazgos: List[str] = []
    # Chromium dibuja un mismo contenedor en varias capas (fondo, borde, radio), así
    # que la misma geometría aparece repetida: se reporta una sola vez.
    vistas = set()

    for drawing in page.get_drawings():
        # Sin relleno es un borde o un separador, no un contenedor.
        if drawing.get("fill") is None:
            continue

        rect = drawing.get("rect")
        if rect is None:
            continue

        # Demasiado chico: badges, viñetas, puntos del terminal-bar, separadores.
        if rect.width < w * MIN_CONTAINER_WIDTH_RATIO or rect.height < h * MIN_CONTAINER_HEIGHT_RATIO:
            continue

        # Casi toda la página: es el fondo del lienzo, no una tarjeta.
        if rect.width > w * PAGE_BACKGROUND_RATIO and rect.height > h * PAGE_BACKGROUND_RATIO:
            continue

        firma = (round(rect.x0), round(rect.y0), round(rect.width), round(rect.height))
        if firma in vistas:
            continue

        if not any(_text_belongs_to_box(t, rect) for t in text_rects):
            vistas.add(firma)
            hallazgos.append(
                f"caja de {rect.width:.0f}x{rect.height:.0f} en ({rect.x0:.0f}, {rect.y0:.0f})"
            )

    return hallazgos


# Dos líneas del mismo párrafo se tocan por diseño: con `line-height` menor que 1 las
# cajas se superponen aunque las letras no. Lo que delata un texto encimado sobre otro
# es que las líneas solapadas pertenezcan a elementos distintos, y el tamaño de fuente
# es la señal: un eyebrow de 19px bajo un título de 69px no es interlineado apretado.
_OVERLAP_TOLERANCE_PT = 2.0
_OVERLAP_SIZE_RATIO = 1.25


def find_text_overlaps(page) -> List[Tuple[str, str]]:
    """Devuelve los pares de líneas de texto que se pisan de verdad en la lámina.

    Reemplaza a la heurística anterior, que marcaba colisión por posición ("el texto
    empieza demasiado arriba") y exceptuaba a todo bloque que contuviera el folio. Al
    encimarse el título sobre la cabecera, PyMuPDF fusionaba ambos en un solo bloque
    —con folio incluido— y la excepción silenciaba justo el defecto que debía cazar.
    """
    lineas = []
    for bloque in page.get_text("dict").get("blocks", []):
        for linea in bloque.get("lines", []):
            spans = linea.get("spans") or []
            texto = "".join(s.get("text", "") for s in spans).strip()
            if texto:
                lineas.append((fitz.Rect(linea["bbox"]), texto, max(s.get("size", 0) for s in spans)))

    solapes: List[Tuple[str, str]] = []
    for i, (rect_a, texto_a, size_a) in enumerate(lineas):
        for rect_b, texto_b, size_b in lineas[i + 1:]:
            corte = rect_a & rect_b
            if not (corte.is_valid and corte.width > _OVERLAP_TOLERANCE_PT and corte.height > _OVERLAP_TOLERANCE_PT):
                continue
            mayor, menor = max(size_a, size_b), max(min(size_a, size_b), 0.1)
            if mayor / menor >= _OVERLAP_SIZE_RATIO:
                solapes.append((texto_a, texto_b))
    return solapes


def _text_belongs_to_box(text_rect, box) -> bool:
    """Indica si un bloque de texto es contenido de la caja, no un vecino que la roza.

    `Rect.intersects` da verdadero con un contacto de borde a borde: un título que
    arranca justo donde termina la tarjeta hacía pasar la caja por llena estando
    vacía. Se exige que el centro del bloque caiga adentro o que la caja cubra al
    menos la mitad de su superficie.
    """
    centro = fitz.Point((text_rect.x0 + text_rect.x1) / 2, (text_rect.y0 + text_rect.y1) / 2)
    if box.contains(centro):
        return True

    solape = fitz.Rect(text_rect) & box
    area_texto = text_rect.get_area()
    if area_texto <= 0:
        return False
    return solape.get_area() >= area_texto * MIN_TEXT_OVERLAP_RATIO


def validate_pdf_structure(
    pdf_bytes: bytes,
    min_pages: int = 5,
    max_pages: int = 16,
) -> Dict[str, Any]:
    """Capa 1: Control estructural determinístico avanzado con PyMuPDF (0 tokens).

    Verifica número de páginas, relación de aspecto 4:5, páginas vacías, placeholders prohibidos,
    safe-zones y colisiones contra header/footer, consistencia de color de fondo y densidad tipográfica.
    """
    errors: List[str] = []
    warnings: List[str] = []
    page_texts: List[str] = []
    repair_actions: List[str] = []

    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        return {
            "passed": False,
            "errors": [f"El archivo no es un PDF válido o está corrupto: {e}"],
            "warnings": [],
            "page_count": 0,
            "needs_repair": False,
            "repair_actions": [],
        }

    page_count = len(doc)

    # 1. Validación de cantidad de páginas
    if page_count < min_pages:
        errors.append(
            f"El carrusel tiene solo {page_count} página(s). Se requieren al menos {min_pages} páginas completas."
        )
    elif page_count > max_pages:
        warnings.append(
            f"El carrusel tiene {page_count} páginas, lo que excede el rango óptimo de {max_pages} slides."
        )

    # 2. Comprobación de relación de aspecto (Debe ser vertical 4:5 ~ 0.80, no apaisado)
    if page_count > 0:
        first_page = doc[0]
        w, h = first_page.rect.width, first_page.rect.height
        if h > 0:
            aspect_ratio = w / h
            if aspect_ratio > 0.95:
                warnings.append(
                    f"El formato del carrusel es horizontal ({w:.0f}x{h:.0f}, ratio {aspect_ratio:.2f}) en vez de vertical 4:5 (~0.80) para consumo móvil."
                )

    # 3. Análisis página por página
    empty_pages = []
    word_heavy_pages = []
    telegraphic_pages = []
    detected_placeholders = []
    footer_collisions = []
    header_collisions = []
    bg_colors = []
    empty_containers = []

    for idx, page in enumerate(doc, start=1):
        h = page.rect.height
        text = page.get_text().strip()
        page_texts.append(text)

        # Contenedores dibujados sin contenido: se revisa incluso en láminas con
        # texto, porque el defecto convive con una página por lo demás correcta.
        for hallazgo in find_empty_containers(page):
            empty_containers.append((idx, f"Slide {idx}: {hallazgo}"))

        if not text:
            empty_pages.append(idx)
            continue

        text_lower = text.lower()
        for placeholder in FORBIDDEN_PLACEHOLDERS:
            if placeholder in text_lower and placeholder not in detected_placeholders:
                detected_placeholders.append(placeholder)

        words = text.split()
        if len(words) > 85:
            word_heavy_pages.append((idx, len(words)))
        elif 1 < idx < page_count and len(words) < 16:
            telegraphic_pages.append((idx, len(words)))

        # Safe-zone inferior: el pie es zona reservada y el cuerpo no debe entrar ahí.
        blocks = page.get_text("blocks")
        for b in blocks:
            y1, b_text = b[3], b[4].strip()
            if not b_text:
                continue
            b_lower = b_text.lower()
            is_footer = any(
                w in b_lower
                for w in [
                    "tech lead", "desliz", "comentario", "opinión",
                    "software engineer", "github/", "swipe", "comment",
                    "thoughts", "save", "follow", "read", "link",
                ]
            )
            if not is_footer and y1 > 0.885 * h:
                footer_collisions.append((idx, f"Slide {idx}: Texto termina a {y1/h*100:.1f}% de la altura, invadiendo el footer"))

        # Texto encimado: se mide la superposición real entre líneas en vez de inferirla
        # a partir de la posición, que daba falsos negativos en el caso más grave y
        # falsos positivos en composiciones legítimamente compactas.
        for texto_a, texto_b in find_text_overlaps(page):
            header_collisions.append(
                (idx, f"Slide {idx}: «{texto_a[:34]}» se encima con «{texto_b[:34]}»")
            )

        # Muestreo de color de fondo en esquina para validar coherencia cromática
        try:
            pix = page.get_pixmap(dpi=36)
            pixel_corner = pix.pixel(10, 10)
            bg_colors.append(pixel_corner[:3])
        except Exception:
            pass

    if empty_pages:
        errors.append(f"Las siguientes páginas no contienen texto o están vacías: {empty_pages}")

    if detected_placeholders:
        errors.append(
            f"Se detectaron textos de plantilla/placeholder prohibidos en el diseño: {detected_placeholders}"
        )

    if empty_containers:
        errors.append(
            f"Contenedor(es) sin contenido en {len(empty_containers)} lámina(s): "
            + "; ".join([c[1] for c in empty_containers[:3]])
        )

    if footer_collisions:
        errors.append(
            f"Desborde tipográfico detectado en {len(footer_collisions)} lámina(s) que colisiona con el pie de página: "
            + "; ".join([c[1] for c in footer_collisions[:3]])
        )
        repair_actions.append("reduce_scale")

    # Invadir la cabecera pesa lo mismo que invadir el pie: en ambos casos hay texto
    # encimado sobre otro texto. Como warning suelto, el bucle de auto-reparación no
    # se enteraba y la lámina salía publicada con el título montado sobre el folio.
    if header_collisions:
        errors.append(
            f"Texto encimado en {len(header_collisions)} lámina(s): "
            + "; ".join([c[1] for c in header_collisions[:3]])
        )
        if "reduce_scale" not in repair_actions:
            repair_actions.append("reduce_scale")

    # Comprobación de coherencia cromática de fondo entre láminas (UI UX Pro Max)
    # Detecta saltos discordantes (ej: blanco a rosa o claro a oscuro) sin penalizar gradientes orgánicos WebGL
    color_jumps = []
    if len(bg_colors) > 1:
        base_rgb = bg_colors[0]
        base_lum = 0.299 * base_rgb[0] + 0.587 * base_rgb[1] + 0.114 * base_rgb[2]
        for i, c in enumerate(bg_colors[1:], start=2):
            c_lum = 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]
            lum_diff = abs(base_lum - c_lum)
            total_diff = abs(base_rgb[0] - c[0]) + abs(base_rgb[1] - c[1]) + abs(base_rgb[2] - c[2])
            if lum_diff > 85 or total_diff > 200:
                color_jumps.append((i, f"Slide {i} salta de RGB{base_rgb} a RGB{c} (diferencia {total_diff:.0f})"))

    if color_jumps:
        errors.append(
            f"Inconsistencia cromática en el fondo: diapositivas alternan colores no armónicos ({'; '.join([c[1] for c in color_jumps[:2]])})."
        )
        repair_actions.append("unify_palette")

    if word_heavy_pages:
        pages_str = ", ".join([f"Slide {p} ({w} palabras)" for p, w in word_heavy_pages])
        warnings.append(
            f"Hacinamiento excesivo (>85 palabras) en: {pages_str}. Podría saturar la lectura móvil."
        )

    if telegraphic_pages:
        pages_str = ", ".join([f"Slide {p} ({w} palabras)" for p, w in telegraphic_pages])
        warnings.append(
            f"Contenido telegráfico insuficiente (<16 palabras) en: {pages_str}. Las láminas deben ser autónomas."
        )

    doc.close()

    passed = len(errors) == 0
    needs_repair = len(repair_actions) > 0 or not passed

    return {
        "passed": passed,
        "page_count": page_count,
        "errors": errors,
        "warnings": warnings,
        "empty_pages": empty_pages,
        "detected_placeholders": detected_placeholders,
        "empty_containers": empty_containers,
        "footer_collisions": footer_collisions,
        "header_collisions": header_collisions,
        "color_jumps": color_jumps,
        "needs_repair": needs_repair,
        "repair_actions": repair_actions,
        "summary": f"Validación estructural {'aprobada' if passed else 'rechazada'} ({page_count} páginas analizadas, {len(footer_collisions)} colisiones, {len(color_jumps)} saltos cromáticos).",
    }


# DPI de las imágenes que se mandan al juez visual. Las láminas son de 1080x1350 px:
# 100 DPI alcanza de sobra para juzgar composición, contraste y safe-zones, y recorta
# el peso de cada request frente a los 130 anteriores.
VISUAL_AUDIT_DPI = 100

# Umbrales para reconocer un contenedor, en fracción del tamaño de la página.
# Por debajo son elementos decorativos (badges, viñetas); por encima del umbral de
# fondo es el lienzo de la lámina, no una tarjeta.
MIN_CONTAINER_WIDTH_RATIO = 0.25
MIN_CONTAINER_HEIGHT_RATIO = 0.12
PAGE_BACKGROUND_RATIO = 0.92

# Porción del bloque de texto que la caja debe cubrir para considerarlo su contenido.
MIN_TEXT_OVERLAP_RATIO = 0.5


def _skipped_visual_audit(reason: str) -> Dict[str, Any]:
    """Resultado para cuando la capa visual no puede correr.

    Marca 'evaluated: False' para que el llamador distinga "el diseño está bien" de
    "nadie lo miró", en lugar de propagar un aprobado sintético.
    """
    print(f"[WARN] Auditoría visual del carrusel omitida: {reason}.")
    return {
        "passed": True,
        "evaluated": False,
        "overall_score": 0.0,
        "summary": f"Auditoría visual omitida ({reason}). Sólo se validó la capa estructural.",
        "issues_detected": [],
    }


def render_pdf_to_images(
    pdf_bytes: bytes,
    dpi: int = 150,
) -> List[bytes]:
    """Renderiza todas las páginas de un PDF en bytes a imágenes PNG en memoria."""
    images = []
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    for page in doc:
        pix = page.get_pixmap(dpi=dpi)
        images.append(pix.tobytes("png"))
    doc.close()
    return images


def _has_vision_credentials(provider: str) -> Tuple[bool, str]:
    """Comprueba que el proveedor tenga con qué correr la auditoría visual."""
    prov = (provider or "").strip().lower()
    if prov == "gemini":
        if not GENAI_AVAILABLE:
            return False, "google-genai no está instalado"
        if not os.getenv("GEMINI_API_KEY"):
            return False, "GEMINI_API_KEY no está configurada"
        return True, ""

    env_var = PROVIDER_API_KEY_ENV.get(prov)
    if env_var and not os.getenv(env_var):
        return False, f"{env_var} no está configurada para el proveedor '{prov}'"
    return True, ""


def evaluate_pdf_visuals(
    pdf_bytes: bytes,
    api_key: Optional[str] = None,
    preferred_model: Optional[str] = None,
    provider: Optional[str] = None,
) -> Dict[str, Any]:
    """Capa 2: auditoría visual multimodal de todas las diapositivas renderizadas.

    Corre sobre el cliente unificado, así que funciona con cualquier proveedor que
    exponga un endpoint multimodal compatible con OpenAI (OpenRouter, OpenAI) además
    del SDK nativo de Gemini. Antes estaba atada a Google: con otro proveedor
    configurado, esta capa sencillamente no se ejecutaba.
    """
    prov = (provider or detect_provider()).strip().lower()

    ok, motivo = _has_vision_credentials(prov)
    if not ok:
        return _skipped_visual_audit(motivo)

    images = render_pdf_to_images(pdf_bytes, dpi=VISUAL_AUDIT_DPI)
    if not images:
        return {
            "passed": False,
            "evaluated": True,
            "overall_score": 1.0,
            "summary": "No se pudieron renderizar las páginas del PDF a imágenes.",
            "issues_detected": ["Fallo al renderizar páginas."],
        }

    prompt_text = (
        f"Audita las {len(images)} diapositivas presentadas arriba. "
        "Verifica especialmente si los textos están bien centrados, si no tocan los bordes, "
        "si el contraste es óptimo sobre el fondo y si mantiene el estilo minimalista para ingenieros. "
        "Entrega tu veredicto exclusivamente en formato JSON."
    )

    raw_text, used_model = generate_llm_vision(
        prompt=prompt_text,
        images=images,
        system_instruction=VISUAL_AUDIT_SYSTEM_PROMPT,
        temperature=0.2,
        provider=prov,
        model=preferred_model,
        api_key=api_key,
        json_response=True,
    )

    if not raw_text:
        return {
            "passed": False,
            "evaluated": False,
            "overall_score": 0.0,
            "summary": "Auditoría visual no completada: ningún modelo de visión respondió.",
            "issues_detected": [f"Sin respuesta del proveedor '{prov}'"],
        }

    result = extract_json_object(raw_text)
    if result is None:
        preview = raw_text[:120].replace("\n", " ")
        print(f"[WARN] El juez visual no devolvió JSON parseable. Respuesta: {preview!r}")
        return {
            "passed": False,
            "evaluated": False,
            "overall_score": 0.0,
            "summary": "Auditoría visual no completada: el veredicto no vino en JSON válido.",
            "issues_detected": ["Respuesta del juez visual sin JSON"],
        }

    # Un diseño pasa rigurosamente si la puntuación es al menos 4.5.
    try:
        score = float(result.get("overall_score", 0.0))
    except (TypeError, ValueError):
        score = 0.0
    result["overall_score"] = score
    if score < 4.5:
        result["passed"] = False
    result.setdefault("passed", True)

    result["evaluated"] = True
    result["evaluated_model"] = used_model
    result["total_slides_audited"] = len(images)
    return result


def summarize_qc_issues(qc_result: Dict[str, Any], max_len: int = 200) -> str:
    """Construye un motivo legible de por qué el QC quedó observado.

    El juez devuelve cuatro scores por criterio y una lista de problemas detectados,
    pero el pipeline sólo propagaba el número agregado. Un badge "⚠️ 3.8/5.0" sin
    explicación no es accionable: el lector no sabe si mirar el texto, los márgenes
    o los iconos.

    Prioriza lo más concreto: errores estructurales, después problemas visuales
    puntuales, después el criterio peor puntuado y por último el resumen.
    """
    if not qc_result:
        return ""

    # 1. Errores estructurales: son deterministas y muy específicos.
    errores = (qc_result.get("structural_check") or {}).get("errors") or []
    if errores:
        return _truncate("; ".join(errores), max_len)

    visual = qc_result.get("visual_check") or {}

    # 2. Problemas concretos que enumeró el juez visual.
    issues = [str(i).strip() for i in (visual.get("issues_detected") or []) if str(i).strip()]
    if issues:
        return _truncate("; ".join(issues), max_len)

    # 3. El criterio peor puntuado, con su justificación.
    criterios = visual.get("criteria") or {}
    peores = [
        (v.get("score"), k, v.get("feedback") or "")
        for k, v in criterios.items()
        if isinstance(v, dict) and isinstance(v.get("score"), (int, float))
    ]
    if peores:
        score, nombre, feedback = min(peores, key=lambda x: x[0])
        etiqueta = CRITERIA_LABELS.get(nombre, nombre.replace("_", " "))
        detalle = f"{etiqueta} ({score}/5.0)"
        if feedback:
            detalle += f": {feedback}"
        return _truncate(detalle, max_len)

    # 4. Último recurso: el resumen ejecutivo.
    return _truncate(visual.get("summary") or qc_result.get("summary") or "", max_len)


def _truncate(texto: str, max_len: int) -> str:
    """Recorta en el límite de palabra para no cortar a mitad de una."""
    texto = " ".join(texto.split())
    if len(texto) <= max_len:
        return texto
    corte = texto[:max_len].rsplit(" ", 1)[0]
    return corte + "…"


# Nombres legibles de los criterios de la rúbrica visual.
CRITERIA_LABELS = {
    "breathing_room_and_safe_zones": "Respiración y safe-zones",
    "canvas_color_cohesion": "Coherencia cromática",
    "typography_and_materials": "Tipografía y materiales",
    "content_autonomy": "Autonomía del contenido",
}


def audit_carousel_pdf(
    pdf_bytes: bytes,
    api_key: Optional[str] = None,
    structural: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Pipeline completo de Control de Calidad: Capa 1 (Estructural) + Capa 2 (Visual).

    `structural` permite reutilizar un análisis ya hecho por el llamador y evitar
    volver a abrir y recorrer el PDF entero.
    """
    # 1. Capa Estructural (0 tokens, fail-fast)
    if structural is None:
        structural = validate_pdf_structure(pdf_bytes)
    if not structural["passed"]:
        return {
            "passed": False,
            "overall_score": 2.0,
            "stage": "structural",
            "structural_check": structural,
            "visual_check": None,
            "reasons": structural["errors"],
            "summary": f"[RECHAZADO] Control Estructural Fallido: {'; '.join(structural['errors'])}",
        }

    # 2. Capa Visual con Gemini Multimodal (Audita TODAS las páginas)
    visual = evaluate_pdf_visuals(pdf_bytes, api_key=api_key)
    visual_ran = visual.get("evaluated", True)
    passed = visual.get("passed", True)
    score = visual.get("overall_score", 0.0)
    pages = structural["page_count"]

    if not visual_ran:
        # Sin auditoría visual sólo podemos afirmar lo que verificó la capa estructural.
        return {
            "passed": True,
            "overall_score": 0.0,
            "visual_audited": False,
            "stage": "structural_only",
            "structural_check": structural,
            "visual_check": visual,
            "reasons": [],
            "summary": f"[ESTRUCTURAL] {pages} páginas validadas sin auditoría visual: {visual.get('summary', '')}",
        }

    return {
        "passed": passed,
        "overall_score": score,
        "visual_audited": True,
        "stage": "complete",
        "structural_check": structural,
        "visual_check": visual,
        "reasons": visual.get("issues_detected", []),
        "summary": f"[APROBADO] QC Aprobado (Score {score:.1f}/5.0 - {pages} páginas verificadas)."
        if passed
        else f"[OBSERVADO] Control Visual con Observaciones (Score {score:.1f}/5.0): {visual.get('summary', '')}",
    }
