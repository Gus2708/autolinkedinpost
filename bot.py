"""Servidor de Bot Interactivo de Telegram con Menú de Proyectos y Showcase para Reclutadores (Compatible con Render Free Tier)."""

from collections import OrderedDict
from datetime import datetime, timezone
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import math
import os
import re
import shutil
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from dotenv import load_dotenv
import requests

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from src.carousel_renderer import generate_native_carousel_pdf
from src.carousel_rotation import get_next_rotating_theme
from src.linkedin import BackendSelector
from src.llm_client import detect_provider, validate_provider_credentials
from src.post_generator import (
    generate_project_showcase_post,
    refine_post_with_feedback,
)
from src.repo_analyzer import (
    fetch_repository_deep_context,
    fetch_user_repositories,
)
from src.telegram_notifier import (
    build_approval_keyboard,
    send_single_project_draft,
    send_telegram_video,
)
from src.video_renderer import generate_technical_video


PAGE_SIZE = 5

# Cache en memoria de repositorios por chat_id. Acotado para no crecer sin límite
# en un proceso de larga vida (Render corre el bot indefinidamente).
MAX_CACHED_CHATS = 50
USER_REPOS_CACHE: "OrderedDict[int, List[Dict[str, Any]]]" = OrderedDict()
USER_ROTATION_CACHE: Dict[int, int] = {}
USER_DRAFTS_CACHE: Dict[int, Dict[str, Any]] = {}
AWAITING_FEEDBACK_CACHE: Dict[int, Dict[str, Any]] = {}


def cache_user_repos(chat_id: int, repos: List[Dict[str, Any]]) -> None:
    """Guarda los repos del chat descartando la entrada más vieja al superar el tope."""
    USER_REPOS_CACHE[chat_id] = repos
    USER_REPOS_CACHE.move_to_end(chat_id)
    while len(USER_REPOS_CACHE) > MAX_CACHED_CHATS:
        USER_REPOS_CACHE.popitem(last=False)


def parse_command(raw_text: str) -> str:
    """Extrae el comando de un mensaje de Telegram de forma tolerante.

    Soporta '/menu', '/menu@MiBot', '/menu argumento' y devuelve cadena vacía para
    cualquier texto que no sea un comando (incluido '@alguien', que antes reventaba
    con IndexError y tiraba abajo el lote entero de updates).
    """
    if not raw_text:
        return ""
    first_token = raw_text.strip().split()
    if not first_token:
        return ""
    token = first_token[0].lower()
    if not token.startswith("/"):
        return ""
    # '/menu@MiBot' -> '/menu'
    return token.split("@", 1)[0]


def is_authorized(chat_id: Optional[int], chat_id_auth: Optional[str]) -> bool:
    """Indica si el chat puede operar el bot.

    Sin TELEGRAM_CHAT_ID configurado el bot queda abierto (modo desarrollo);
    con él configurado, sólo ese chat pasa.
    """
    if not chat_id_auth:
        return True
    return str(chat_id) == str(chat_id_auth)


class HealthCheckHandler(BaseHTTPRequestHandler):
    """Servidor HTTP mínimo para que el Free Tier de Render mantenga el Web Service activo."""
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Auto LinkedIn Post Bot is running OK!")

    def log_message(self, format, *args):
        pass  # Evitar logs ruidosos de healthchecks automáticos


def start_health_check_server():
    """Inicia el servidor HTTP de healthcheck en segundo plano para Render."""
    port_str = os.getenv("PORT")
    if not port_str:
        return
    try:
        port = int(port_str)
        server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
        print(f"[INFO] Servidor HTTP de Healthcheck iniciado en el puerto {port} (Render Free Tier).")
        server.serve_forever()
    except Exception as e:
        print(f"[WARN] No se pudo iniciar el servidor HTTP de healthcheck: {e}")


def telegram_api_request(bot_token: str, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Ejecuta una petición a la API de Telegram."""
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    try:
        response = requests.post(url, json=payload, timeout=30)
        return response.json()
    except Exception as e:
        print(f"[ERROR] Error llamando a Telegram API ({method}): {e}")
        return {"ok": False, "error": str(e)}


def build_repo_keyboard(repos: List[Dict[str, Any]], page: int = 0) -> Dict[str, Any]:
    """Genera el teclado inline de Telegram con paginación de repositorios."""
    start_idx = page * PAGE_SIZE
    end_idx = start_idx + PAGE_SIZE
    current_page_repos = repos[start_idx:end_idx]

    inline_keyboard = []

    for idx, repo in enumerate(current_page_repos, start=start_idx):
        lang = repo.get("language") or "General"
        # fetch_user_repositories expone la clave como 'stars', no como el 'stargazers_count' crudo de la API.
        stars = repo.get("stars", 0)
        star_txt = f" ⭐{stars}" if stars > 0 else ""
        button_text = f"📦 {repo['name']} ({lang}){star_txt}"
        callback_data = f"sc:{idx}"
        inline_keyboard.append([{"text": button_text, "callback_data": callback_data}])

    # Botones de navegación (Anterior / Siguiente)
    nav_row = []
    if page > 0:
        nav_row.append({"text": "⬅️ Anterior", "callback_data": f"page:{page - 1}"})
    if end_idx < len(repos):
        nav_row.append({"text": "Siguiente ➡️", "callback_data": f"page:{page + 1}"})

    if nav_row:
        inline_keyboard.append(nav_row)

    return {"inline_keyboard": inline_keyboard}


def handle_menu_command(
    bot_token: str,
    chat_id: int,
    username: str,
    gh_token: Optional[str] = None,
):
    """Maneja el comando /menu o /proyectos listando los repositorios del usuario."""
    telegram_api_request(bot_token, "sendMessage", {
        "chat_id": chat_id,
        "text": f"🔍 <b>Consultando repositorios en GitHub para <code>@{html.escape(username)}</code>...</b>",
        "parse_mode": "HTML",
    })

    repos = fetch_user_repositories(username, token=gh_token)

    if not repos:
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": f"❌ No se encontraron repositorios públicos para <code>@{html.escape(username)}</code> o la cuenta no tiene actividad pública visible.",
            "parse_mode": "HTML",
        })
        return

    # Guardar en cache para responder a callbacks
    cache_user_repos(chat_id, repos)

    reply_markup = build_repo_keyboard(repos, page=0)
    total = len(repos)
    text = (
        f"🚀 <b>Portafolio de Repositorios ({total} encontrados)</b>\n\n"
        f"Seleccioná un proyecto de <code>@{html.escape(username)}</code> para generar su <b>Post de LinkedIn (Estrategia 2026)</b>, "
        f"su <b>Primer Comentario</b> y su <b>Carrusel Nativo 4:5 (HTML/CSS)</b>:\n"
    )

    telegram_api_request(bot_token, "sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": reply_markup,
    })


def extract_post_from_telegram_message(text: str) -> Optional[str]:
    """Extrae el contenido limpio de un post de LinkedIn a partir del texto del mensaje de Telegram."""
    if not text:
        return None
    if "POST DE LINKEDIN" in text:
        after_header = text.split("POST DE LINKEDIN", 1)[1]
        lines = after_header.splitlines()
        cleaned_lines = []
        started = False
        for line in lines:
            if not started:
                if line.strip().startswith("(") and ("toca" in line.lower() or "copiar" in line.lower() or ":" in line):
                    continue
                if not line.strip():
                    continue
                started = True
            cleaned_lines.append(line)
        extracted = "\n".join(cleaned_lines).strip()
        if extracted:
            return extracted
    return text.strip() if len(text.strip()) > 30 else None


# El mensaje de un `HTTPError` arrastra la URL completa del request fallido. En la
# subida del carrusel esa URL es la prefirmada de S3, con `X-Amz-Signature` y las
# credenciales en el query string, y el error termina impreso en el chat de Telegram.
_URL_WITH_QUERY = re.compile(r"(https?://[^\s?]+)\?\S*")


def redact_sensitive_urls(text: str) -> str:
    """Borra el query string de cualquier URL antes de mostrarla al usuario."""
    return _URL_WITH_QUERY.sub(r"\1?[redactado]", text)


def format_api_error(e: Exception) -> str:
    """Extrae el mensaje descriptivo del cuerpo de respuesta HTTP, sin filtrar secretos."""
    message = str(e)
    resp = getattr(e, "response", None)
    if resp is not None:
        detail = None
        try:
            data = resp.json()
            if isinstance(data, dict):
                detail = data.get("message") or data.get("error") or data.get("detail")
        except Exception:
            text = getattr(resp, "text", "")
            if text and len(text.strip()) < 300:
                detail = text.strip()
        if detail:
            message = f"{message} — Detalle: {detail}"
    return redact_sensitive_urls(message)


# Publora no publica en el instante en que se aprueba: programa la entrega en
# `now + 1min` y escalona +3min por cada post de la misma tanda. Un sondeo de
# ventana fija arrancaba antes del horario programado y expiraba antes de que
# LinkedIn recibiera el post, así que la confirmación en vivo nunca llegaba del
# segundo post en adelante. La ventana se deriva del horario, no al revés.
POLL_INTERVAL_SECONDS = 5.0
POLL_GRACE_SECONDS = 180.0
POLL_MAX_INITIAL_WAIT_SECONDS = 900.0


def parse_scheduled_time(value: Any) -> Optional[datetime]:
    """Convierte un timestamp ISO-8601 de Publora en un datetime con zona UTC."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def resolve_poll_plan(
    scheduled_at: Optional[str],
    poll_interval: float = POLL_INTERVAL_SECONDS,
    grace_seconds: float = POLL_GRACE_SECONDS,
    max_initial_wait: float = POLL_MAX_INITIAL_WAIT_SECONDS,
    now: Optional[datetime] = None,
) -> tuple[float, int]:
    """Calcula cuánto esperar antes del primer sondeo y cuántos intentos cubren la entrega.

    Devuelve `(espera_inicial, intentos)`. Sin horario conocido la espera es cero y
    sólo queda el margen de gracia, que sigue siendo mayor que la ventana fija previa.
    """
    interval = poll_interval if poll_interval > 0 else POLL_INTERVAL_SECONDS
    initial_wait = 0.0

    target = parse_scheduled_time(scheduled_at)
    if target is not None:
        reference = now or datetime.now(timezone.utc)
        delay = (target - reference).total_seconds()
        initial_wait = min(max(delay, 0.0), max_initial_wait)

    attempts = max(1, math.ceil(max(grace_seconds, interval) / interval))
    return initial_wait, attempts


def poll_publora_status(
    bot_token: str,
    chat_id: int,
    post_group_id: str,
    message_id: Optional[int] = None,
    backend: str = "publora",
    has_carousel: bool = True,
    scheduled_at: Optional[str] = None,
    max_attempts: Optional[int] = None,
    poll_interval: float = POLL_INTERVAL_SECONDS,
    selector: Optional[BackendSelector] = None,
    sleeper: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Sondea el estado de publicación en Publora hasta que esté en vivo ('published'), falle o expire el tiempo."""
    if selector is None:
        selector = BackendSelector()

    sleep = sleeper or time.sleep
    initial_wait, planned_attempts = resolve_poll_plan(scheduled_at, poll_interval=poll_interval)
    if max_attempts is None:
        max_attempts = planned_attempts

    # Esperar hasta el horario programado antes de gastar requests: sondear antes
    # de que Publora entregue sólo devuelve "scheduled" y consume la ventana.
    if initial_wait > 0 and poll_interval > 0:
        sleep(initial_wait)

    carousel_line = "• <b>Carrusel:</b> Documento PDF incluido 📄\n" if has_carousel else ""

    def _deliver_status_text(text: str) -> None:
        if message_id:
            res = telegram_api_request(bot_token, "editMessageText", {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            })
            if not res.get("ok"):
                telegram_api_request(bot_token, "sendMessage", {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                })
        else:
            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            })

    for attempt in range(1, max_attempts + 1):
        if poll_interval > 0:
            sleep(poll_interval)
        try:
            status_data = selector.get_post_status(post_group_id)
        except Exception as e:
            print(f"[WARN] Error consultando estado en Publora ({post_group_id}, intento {attempt}): {e}")
            continue

        raw_status = str(status_data.get("status", "")).lower()
        posts = status_data.get("posts", [])
        posted_id = None
        for p in posts:
            if isinstance(p, dict) and p.get("postedId"):
                posted_id = p.get("postedId")
                break

        if raw_status == "published" or any(isinstance(p, dict) and p.get("status") == "published" for p in posts):
            resolved_id = posted_id or post_group_id
            link_html = ""
            if posted_id:
                clean_id = str(posted_id)
                link_html = f"\n🔗 <a href=\"https://www.linkedin.com/feed/update/{html.escape(clean_id)}\">Ver publicación en LinkedIn</a>"

            live_msg = (
                "✅ <b>¡Post CONFIRMADO EN VIVO en LinkedIn!</b> 🚀\n"
                f"• <b>Backend:</b> {html.escape(backend.upper())}\n"
                f"{carousel_line}"
                f"• <b>ID de LinkedIn:</b> <code>{html.escape(str(resolved_id))}</code>"
                f"{link_html}"
            )
            _deliver_status_text(live_msg)
            return {"status": "published", "posted_id": resolved_id, "attempts": attempt}

        elif raw_status == "failed" or any(isinstance(p, dict) and p.get("status") == "failed" for p in posts):
            error_info = status_data.get("error")
            if not error_info:
                for p in posts:
                    if isinstance(p, dict) and p.get("error"):
                        error_info = p.get("error")
                        break
            fail_msg = (
                f"❌ <b>Error al publicar en LinkedIn:</b> <i>{html.escape(str(error_info or 'Rechazado por la plataforma'))}</i>\n"
                f"• <b>ID:</b> <code>{html.escape(str(post_group_id))}</code>"
            )
            _deliver_status_text(fail_msg)
            return {"status": "failed", "error": error_info, "attempts": attempt}

    # Timeout alcanzado sin confirmación
    timeout_msg = (
        "ℹ️ <b>El post continúa procesándose en Publora.</b>\n"
        f"• <b>ID:</b> <code>{html.escape(str(post_group_id))}</code>\n"
        "La confirmación final tardó más de lo habitual; podés revisar tu feed de LinkedIn en unos instantes."
    )
    _deliver_status_text(timeout_msg)
    return {"status": "timeout", "attempts": max_attempts}


def start_publora_status_poller(
    bot_token: str,
    chat_id: int,
    post_group_id: str,
    message_id: Optional[int] = None,
    backend: str = "publora",
    has_carousel: bool = True,
    scheduled_at: Optional[str] = None,
    run_async: bool = True,
) -> Optional[threading.Thread]:
    """Inicia el sondeo en segundo plano (o síncrono si run_async=False para tests)."""
    if not run_async:
        poll_publora_status(
            bot_token=bot_token,
            chat_id=chat_id,
            post_group_id=post_group_id,
            message_id=message_id,
            backend=backend,
            has_carousel=has_carousel,
            scheduled_at=scheduled_at,
            poll_interval=0,
        )
        return None

    t = threading.Thread(
        target=poll_publora_status,
        kwargs={
            "bot_token": bot_token,
            "chat_id": chat_id,
            "post_group_id": post_group_id,
            "message_id": message_id,
            "backend": backend,
            "has_carousel": has_carousel,
            "scheduled_at": scheduled_at,
        },
        daemon=True,
    )
    t.start()
    return t


def handle_approval_callback(
    bot_token: str,
    chat_id: int,
    callback_id: str,
    action: str,
    target_id: str,
    message_text: Optional[str] = None,
) -> None:
    """Gestiona los botones interactivos de Publicar en LinkedIn o Ajustar/Feedback."""
    telegram_api_request(bot_token, "answerCallbackQuery", {"callback_query_id": callback_id})

    draft = USER_DRAFTS_CACHE.get(chat_id)
    post_text = None
    if draft and draft.get("post"):
        post_text = draft["post"]
    elif message_text:
        post_text = extract_post_from_telegram_message(message_text)

    if action == "publi":
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": "🚀 <b>Publicando post en LinkedIn sin intervención humana...</b>",
            "parse_mode": "HTML",
        })

        selector = BackendSelector()

        # 1. Intentar publicación directa de borrador si target_id es un draft ID
        post_group_id = None
        if target_id.startswith("draft_"):
            post_group_id = target_id[len("draft_"):]
        elif draft and draft.get("draft_id"):
            post_group_id = draft.get("draft_id")
        elif len(target_id) in (24, 36) and ("-" in target_id or target_id.isalnum()):
            post_group_id = target_id

        if post_group_id and selector.active_backend == "publora":
            try:
                pub_res = selector.publish_draft(post_group_id)
                post_id = pub_res.get("id") or pub_res.get("raw", {}).get("postGroupId") or post_group_id
                backend = pub_res.get("backend", "publora")
                scheduled_at = pub_res.get("scheduled_at")

                is_video = bool(draft and draft.get("video_bytes"))
                format_line = "• <b>Video:</b> Clip técnico MP4 persistido en Publora 🎬\n" if is_video else "• <b>Carrusel:</b> Documento PDF persistido en Publora 📄\n"

                queued_msg = (
                    "⏳ <b>¡Post publicado y encolado en Publora para entrega a LinkedIn!</b>\n"
                    f"• <b>Backend:</b> {html.escape(backend.upper())}\n"
                    f"{format_line}"
                )
                if post_id:
                    queued_msg += f"• <b>ID de Publicación:</b> <code>{html.escape(str(post_id))}</code>\n"
                queued_msg += "\n<i>Sondeando confirmación de entrega en vivo en LinkedIn...</i>"

                sent_res = telegram_api_request(bot_token, "sendMessage", {
                    "chat_id": chat_id,
                    "text": queued_msg,
                    "parse_mode": "HTML",
                })
                msg_id = sent_res.get("result", {}).get("message_id") if isinstance(sent_res, dict) else None
                USER_DRAFTS_CACHE.pop(chat_id, None)

                start_publora_status_poller(
                    bot_token=bot_token,
                    chat_id=chat_id,
                    post_group_id=str(post_id),
                    message_id=msg_id,
                    backend=backend,
                    has_carousel=not is_video,
                    scheduled_at=scheduled_at,
                )
                return
            except Exception as e:
                err_msg = format_api_error(e)
                print(f"[WARN] Error publicando borrador pre-creado ({post_group_id}): {err_msg}")
                # Solo intentar fallback de creación desde cero si el borrador expiró o no existe (404)
                if "404" not in str(e):
                    telegram_api_request(bot_token, "sendMessage", {
                        "chat_id": chat_id,
                        "text": f"❌ <b>Error al programar borrador en Publora:</b> <i>{html.escape(err_msg)}</i>\n• <b>ID:</b> <code>{html.escape(str(post_group_id))}</code>",
                        "parse_mode": "HTML",
                    })
                    return
                print(f"[INFO] Borrador {post_group_id} no encontrado (404), intentando fallback local...")

        # 2. Fallback legacy o no-draft: requiere texto del borrador
        if not post_text:
            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": "⚠️ <b>No se encontró un borrador activo para publicar.</b>",
                "parse_mode": "HTML",
            })
            return

        try:
            pdf_bytes = draft.get("pdf_bytes") if draft else None
            video_bytes = draft.get("video_bytes") if draft else None

            if not pdf_bytes and not video_bytes:
                carousel_path = os.path.join("data", f"latest_carousel_{chat_id}.pdf")
                if os.path.exists(carousel_path):
                    try:
                        with open(carousel_path, "rb") as f:
                            pdf_bytes = f.read()
                    except Exception:
                        pdf_bytes = None

                video_path = os.path.join("data", f"latest_video_{chat_id}.mp4")
                if os.path.exists(video_path):
                    try:
                        with open(video_path, "rb") as f:
                            video_bytes = f.read()
                    except Exception:
                        video_bytes = None

            publish_kwargs = {"text": post_text, "pdf_bytes": pdf_bytes}
            if video_bytes:
                publish_kwargs["video_bytes"] = video_bytes
            pub_res = selector.publish(**publish_kwargs)
            post_id = pub_res.get("id") or pub_res.get("raw", {}).get("postGroupId")
            backend = pub_res.get("backend", "publora")
            scheduled_at = pub_res.get("scheduled_at")

            is_video = bool(video_bytes)
            has_carousel = bool(pdf_bytes)
            if is_video:
                media_line = "• <b>Video:</b> Clip técnico MP4 adjunto 🎬\n"
            elif has_carousel:
                media_line = "• <b>Carrusel:</b> Documento PDF adjunto 📄\n"
            else:
                media_line = ""

            if backend == "publora" and post_id:
                queued_msg = (
                    "⏳ <b>¡Post publicado y encolado en Publora para entrega a LinkedIn!</b>\n"
                    f"• <b>Backend:</b> {html.escape(backend.upper())}\n"
                    f"{media_line}"
                    f"• <b>ID de Publicación:</b> <code>{html.escape(str(post_id))}</code>\n\n"
                    "<i>Sondeando confirmación de entrega en vivo en LinkedIn...</i>"
                )
                sent_res = telegram_api_request(bot_token, "sendMessage", {
                    "chat_id": chat_id,
                    "text": queued_msg,
                    "parse_mode": "HTML",
                })
                msg_id = sent_res.get("result", {}).get("message_id") if isinstance(sent_res, dict) else None
                USER_DRAFTS_CACHE.pop(chat_id, None)

                start_publora_status_poller(
                    bot_token=bot_token,
                    chat_id=chat_id,
                    post_group_id=str(post_id),
                    message_id=msg_id,
                    backend=backend,
                    has_carousel=has_carousel,
                    scheduled_at=scheduled_at,
                )
                return
            else:
                success_msg = (
                    "✅ <b>¡Post publicado en LinkedIn exitosamente!</b>\n"
                    f"• <b>Backend:</b> {html.escape(backend.upper())}\n"
                    f"{media_line}"
                )
                if post_id:
                    success_msg += f"• <b>ID de Publicación:</b> <code>{html.escape(str(post_id))}</code>\n"

                telegram_api_request(bot_token, "sendMessage", {
                    "chat_id": chat_id,
                    "text": success_msg,
                    "parse_mode": "HTML",
                })
                USER_DRAFTS_CACHE.pop(chat_id, None)
        except Exception as e:
            err_msg = format_api_error(e)
            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": f"❌ <b>Error al publicar en LinkedIn:</b> <i>{html.escape(err_msg)}</i>",
                "parse_mode": "HTML",
            })

    elif action == "feedb":
        if not post_text:
            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": "⚠️ <b>No hay borrador activo para ajustar.</b>",
                "parse_mode": "HTML",
            })
            return

        if not draft:
            draft = {
                "post": post_text,
                "repo_name": target_id.replace("_", "/"),
                "language": "es",
            }

        AWAITING_FEEDBACK_CACHE[chat_id] = draft
        active_provider = (os.getenv("LLM_PROVIDER") or detect_provider()).upper()
        prompt_text = (
            "✏️ <b>Modo Feedback Activo:</b>\n"
            "Escribí en tu próximo mensaje qué querés cambiar, agregar o ajustar de este post.\n\n"
            f"El modelo configurado ({html.escape(active_provider)}) va a re-elaborar el texto aplicando exactamente tus indicaciones y te volverá a mostrar el borrador con los botones de aprobación.\n"
            "<i>(Envía /cancelar para salir sin cambios)</i>"
        )
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": prompt_text,
            "parse_mode": "HTML",
        })


def handle_video_callback(
    bot_token: str,
    chat_id: int,
    callback_id: str,
    target_id: str,
    message_text: Optional[str] = None,
    gh_token: Optional[str] = None,
) -> None:
    """Gestiona el botón interactivo para compilar y enviar un video técnico MP4 a demanda."""
    telegram_api_request(bot_token, "answerCallbackQuery", {
        "callback_query_id": callback_id,
        "text": "🎬 Iniciando renderizado de video...",
    })

    telegram_api_request(bot_token, "sendMessage", {
        "chat_id": chat_id,
        "text": "🎬 <b>Compilando video técnico MP4 (Hyperframes + GSAP)...</b>\n<i>Extrayendo arquitectura, métricas e interpolaciones. Esto puede tomar unos segundos.</i>",
        "parse_mode": "HTML",
    })

    draft = USER_DRAFTS_CACHE.get(chat_id)
    repo_name = None
    post_text = None
    commits = []
    carousel_script = ""
    theme_id = None
    language = "es"

    if draft:
        repo_name = draft.get("repo_name")
        post_text = draft.get("post")
        commits = draft.get("commits", [])
        carousel_script = draft.get("carousel_script", "")
        theme_id = draft.get("video_theme") or draft.get("carousel_theme_id")
        language = draft.get("language", "es")

    if not post_text and message_text:
        post_text = extract_post_from_telegram_message(message_text)

    if not repo_name:
        if message_text:
            match = re.search(r"Proyecto(?:\s*\[\d+/\d+\])?:\s*(?:<code>)?([^<\n\r]+)(?:</code>)?", message_text)
            if match:
                repo_name = match.group(1).strip()
        if not repo_name and target_id and not target_id.startswith("draft_"):
            repo_name = target_id.replace("_", "/")
        if not repo_name:
            repo_name = "proyecto"

    # Si no tenemos commits en el cache, intentar extraerlos
    if not commits and repo_name and repo_name != "proyecto":
        try:
            from src.repo_analyzer import fetch_repository_deep_context
            ctx = fetch_repository_deep_context(repo_name, token=gh_token)
            commits = ctx.get("commits", [])
        except Exception:
            commits = []

    # Pre-check external video tooling availability (e.g. Render Python runtime lacks Node/FFmpeg)
    has_video_cli = bool(shutil.which("hyperframes") or shutil.which("npx"))
    has_ffmpeg = bool(shutil.which("ffmpeg"))
    if not has_video_cli or not has_ffmpeg:
        missing = []
        if not has_video_cli:
            missing.append("Hyperframes CLI / npx")
        if not has_ffmpeg:
            missing.append("FFmpeg")
        missing_str = ", ".join(missing)
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": (
                "⚠️ <b>La generación de video a demanda no está disponible en este entorno.</b>\n"
                f"<i>Faltan dependencias del sistema: {html.escape(missing_str)}.</i>\n"
                "💡 <i>Usá el workflow de GitHub Actions con la opción <code>video: true</code> para compilar el MP4.</i>"
            ),
            "parse_mode": "HTML",
        })
        return

    # Renderizar video
    try:
        video_res = generate_technical_video(
            project_name=repo_name,
            commits=commits,
            carousel_script=carousel_script,
            post_text=post_text,
            theme_id=theme_id,
            language=language,
        )
    except Exception as e:
        video_res = {"success": False, "error": str(e)}

    if video_res.get("success") and video_res.get("video_bytes"):
        video_bytes = video_res["video_bytes"]
        clean_video_filename = f"video_{repo_name.replace('/', '_')}.mp4"
        theme_name = video_res.get("theme_name") or "Técnico"
        dur = video_res.get("duration", 20.0)

        # Cache en disco para publicación posterior
        try:
            os.makedirs("data", exist_ok=True)
            with open(os.path.join("data", f"latest_video_{chat_id}.mp4"), "wb") as f:
                f.write(video_bytes)
        except Exception:
            pass

        # Actualizar cache en memoria
        if draft:
            draft["video_bytes"] = video_bytes
            draft["video_metadata"] = video_res
            USER_DRAFTS_CACHE[chat_id] = draft
        else:
            USER_DRAFTS_CACHE[chat_id] = {
                "repo_name": repo_name,
                "post": post_text,
                "video_bytes": video_bytes,
                "video_metadata": video_res,
                "language": language,
            }

        # Si Publora está configurado y hay post_text, sincronizar nuevo borrador con video
        selector = BackendSelector()
        if selector.active_backend == "publora" and post_text:
            try:
                new_draft = selector.create_draft(
                    text=post_text,
                    pdf_bytes=draft.get("pdf_bytes") if draft else None,
                    video_bytes=video_bytes,
                )
                new_id = new_draft.get("id")
                if new_id:
                    USER_DRAFTS_CACHE[chat_id]["draft_id"] = new_id
            except Exception as e:
                print(f"[WARN] No se pudo sincronizar el video con Publora: {e}")

        caption = (
            f"🎬 <b>Video Técnico listo:</b> <code>{html.escape(repo_name)}</code>\n"
            f"🎨 <b>Estilo:</b> {html.escape(theme_name)} ({dur:.0f}s)\n\n"
            "💡 <i>¡Video generado a demanda! Ya quedó asociado a este borrador. Al presionar <b>🚀 Publicar en LinkedIn</b> se publicará con el video.</i>"
        )

        send_telegram_video(
            bot_token=bot_token,
            chat_id=str(chat_id),
            video_bytes=video_bytes,
            filename=clean_video_filename,
            caption=caption,
            duration=int(round(dur)),
        )
    else:
        err = video_res.get("error", "Error desconocido durante la compilación del video.")
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": f"⚠️ <b>No se pudo generar el video para <code>{html.escape(repo_name)}</code>:</b>\n<i>{html.escape(str(err))}</i>\n\n💡 <i>Verificá que Hyperframes CLI y FFmpeg estén disponibles en el entorno.</i>",
            "parse_mode": "HTML",
        })


def handle_callback_query(
    bot_token: str,
    callback_query: Dict[str, Any],
    gh_token: Optional[str] = None,
    chat_id_auth: Optional[str] = None,
):
    """Procesa los clicks en los botones de repositorios y paginación."""
    cb_id = callback_query.get("id")
    chat_id = callback_query.get("message", {}).get("chat", {}).get("id")
    message_id = callback_query.get("message", {}).get("message_id")
    message_text = callback_query.get("message", {}).get("text", "")
    data = callback_query.get("data", "")

    # Los callbacks disparan generación con LLM y llamadas a la API de GitHub, así que
    # exigen el mismo control de acceso que los mensajes de texto.
    if not is_authorized(chat_id, chat_id_auth):
        print(f"[WARN] Callback descartado de chat no autorizado: {chat_id}")
        telegram_api_request(bot_token, "answerCallbackQuery", {"callback_query_id": cb_id})
        return

    # Botones de Aprobación y Feedback de Publicación
    if data.startswith("publi_"):
        handle_approval_callback(bot_token, chat_id, cb_id, "publi", data.split("_", 1)[1], message_text=message_text)
        return

    if data.startswith("feedb_"):
        handle_approval_callback(bot_token, chat_id, cb_id, "feedb", data.split("_", 1)[1], message_text=message_text)
        return

    if data.startswith("vid_"):
        handle_video_callback(
            bot_token=bot_token,
            chat_id=chat_id,
            callback_id=cb_id,
            target_id=data.split("_", 1)[1],
            message_text=message_text,
            gh_token=gh_token,
        )
        return

    telegram_api_request(bot_token, "answerCallbackQuery", {"callback_query_id": cb_id})

    repos = USER_REPOS_CACHE.get(chat_id)
    if not repos:
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": "⚠️ La sesión expiró. Por favor enviá /menu para volver a cargar tus repositorios.",
        })
        return

    # Paginación
    if data.startswith("page:"):
        try:
            page = int(data.split(":", 1)[1])
        except (IndexError, ValueError):
            print(f"[WARN] callback_data de paginación malformado: {data!r}")
            return
        page = max(0, page)
        reply_markup = build_repo_keyboard(repos, page=page)
        telegram_api_request(bot_token, "editMessageReplyMarkup", {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": reply_markup,
        })
        return

    # Generación de showcase para un proyecto (Español o Inglés)
    if data.startswith("sc:") or data.startswith("sc_en:"):
        is_english = data.startswith("sc_en:")
        try:
            repo_idx = int(data.split(":", 1)[1])
        except (IndexError, ValueError):
            print(f"[WARN] callback_data de showcase malformado: {data!r}")
            return
        if not 0 <= repo_idx < len(repos):
            return

        selected_repo = repos[repo_idx]
        repo_full_name = selected_repo["full_name"]
        lang = "en" if is_english else "es"
        provider = os.getenv("LLM_PROVIDER") or detect_provider()
        model_name = os.getenv("LLM_MODEL") or (os.getenv("GEMINI_MODEL") if provider.strip().lower() == "gemini" else None)

        # 1. Notificar inicio de análisis
        if is_english:
            status_msg = f"⏳ <b>Generating English version (US Tech Standard) for <code>{html.escape(repo_full_name)}</code> with {provider.upper()}...</b>"
        else:
            status_msg = f"⏳ <b>Analizando arquitectura y README de <code>{html.escape(repo_full_name)}</code> con {provider.upper()}...</b>"

        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": status_msg,
            "parse_mode": "HTML",
        })

        # 2. Extraer contexto profundo (README, lenguajes, archivos)
        repo_context = fetch_repository_deep_context(repo_full_name, token=gh_token)

        # 3. Generar post con el LLM correspondiente
        showcase = generate_project_showcase_post(
            repo_context=repo_context,
            api_key=None,
            model_name=model_name,
            language=lang,
            provider=provider,
        )

        if not showcase or not showcase.get("post"):
            err_text = "❌ Temporary error analyzing repository. Please try again." if is_english else f"❌ Hubo un error temporal al analizar <code>{html.escape(repo_full_name)}</code>. Por favor intentá nuevamente."
            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": err_text,
                "parse_mode": "HTML",
            })
            return

        # Botón para alternar al otro idioma
        if is_english:
            toggle_markup = {
                "inline_keyboard": [
                    [{"text": "🇪🇸 Generar versión en Español (ES)", "callback_data": f"sc:{repo_idx}"}]
                ]
            }
        else:
            toggle_markup = {
                "inline_keyboard": [
                    [{"text": "🇬🇧 Generar todo en Inglés (EN)", "callback_data": f"sc_en:{repo_idx}"}]
                ]
            }

        # 4. Generar carrusel PDF nativo (HTML/CSS 1080x1350 px, 4:5 vertical) y auditar con QC
        pdf_bytes = None
        qc_result = {}
        carousel_script = showcase.get("carousel_script", "")
        if carousel_script:
            theme = get_next_rotating_theme(context_key=f"chat_{chat_id}")

            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": f"🎨 <b>Compilando carrusel nativo 4:5 (HTML/CSS) con estilo '{html.escape(theme.name)}'...</b>",
                "parse_mode": "HTML",
            })
            pdf_bytes, _, _, qc_result = generate_native_carousel_pdf(
                carousel_script=carousel_script,
                project_name=repo_full_name,
                theme_id=theme.id,
                language=lang,
            )

        # Pre-crear borrador en Publora si está activo (para persistir carrusel en S3)
        draft_id = None
        selector = BackendSelector()
        if selector.active_backend == "publora":
            try:
                res = selector.create_draft(text=showcase["post"], pdf_bytes=pdf_bytes)
                draft_id = res.get("id")
            except Exception as e:
                print(f"[WARN] Error pre-creando borrador en Publora para showcase ({repo_full_name}): {e}")

        # Guardar en cache de borradores activos para aprobación/feedback
        USER_DRAFTS_CACHE[chat_id] = {
            "repo_name": repo_full_name,
            "post": showcase["post"],
            "first_comment": showcase.get("first_comment", ""),
            "carousel_script": carousel_script,
            "quality_score": showcase.get("quality_score", 5.0),
            "used_model": showcase.get("used_model", model_name or "LLM"),
            "pdf_bytes": pdf_bytes,
            "pdf_qc": qc_result,
            "humanizer_qc": showcase.get("humanizer_qc"),
            "language": lang,
            "draft_id": draft_id,
            "commits": repo_context.get("commits", []) if repo_context else [],
            "carousel_theme_id": theme.id if carousel_script and "theme" in locals() else None,
            "video_theme": theme.id if carousel_script and "theme" in locals() else None,
        }

        # Combinar botón de idioma con botones de aprobación de publicación
        approval_kb = build_approval_keyboard(repo_full_name, draft_id=draft_id)
        combined_rows = list(toggle_markup.get("inline_keyboard", [])) + list(
            approval_kb.get("inline_keyboard", [])
        )
        combined_markup = {"inline_keyboard": combined_rows}

        # 5. Enviar el paquete estructurado completo con el PDF adjunto y botones
        send_single_project_draft(
            bot_token=bot_token,
            chat_id=str(chat_id),
            repo_name=repo_full_name,
            post_text=showcase["post"],
            first_comment=showcase.get("first_comment", ""),
            carousel_script=carousel_script,
            quality_score=showcase.get("quality_score", 5.0),
            model_name=showcase.get("used_model", model_name or "LLM"),
            reply_markup=combined_markup,
            project_index=1,
            total_projects=1,
            pdf_bytes=pdf_bytes,
            pdf_qc=qc_result,
            humanizer_qc=showcase.get("humanizer_qc"),
            quality_evaluated=showcase.get("quality_evaluated", True),
        )


def handle_user_text_message(
    bot_token: str,
    chat_id: int,
    raw_text: str,
    username: Optional[str] = None,
    gh_token: Optional[str] = None,
) -> None:
    """Procesa mensajes de texto del usuario, incluyendo comandos y modo feedback."""
    cmd = parse_command(raw_text)

    # 1. Modo Feedback: si el usuario está revisando un borrador activo
    if chat_id in AWAITING_FEEDBACK_CACHE:
        if cmd in ["/cancel", "/cancelar"]:
            del AWAITING_FEEDBACK_CACHE[chat_id]
            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": "❌ <b>Edición y feedback cancelados.</b>",
                "parse_mode": "HTML",
            })
            return

        draft = AWAITING_FEEDBACK_CACHE.pop(chat_id)
        active_provider = (os.getenv("LLM_PROVIDER") or detect_provider()).upper()
        configured_model = os.getenv("LLM_MODEL") or (
            os.getenv("GEMINI_MODEL") if active_provider == "GEMINI" else None
        )
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": f"⏳ <b>Aplicando tu feedback con {html.escape(active_provider)}...</b>",
            "parse_mode": "HTML",
        })

        try:
            refined = refine_post_with_feedback(
                original_post=draft["post"],
                user_feedback=raw_text,
                repo_name=draft.get("repo_name", "proyecto"),
                language=draft.get("language", "es"),
                model_name=configured_model,
            )
            draft["post"] = refined["post"]
            draft["humanizer_qc"] = refined.get("humanizer_qc")
            draft["used_model"] = refined.get("used_model") or configured_model or active_provider

            # Invalidate or refresh Publora draft so publishing never sends stale pre-feedback text
            draft["draft_id"] = None
            selector = BackendSelector()
            if selector.active_backend == "publora":
                try:
                    new_draft = selector.create_draft(
                        text=draft["post"],
                        pdf_bytes=draft.get("pdf_bytes"),
                        video_bytes=draft.get("video_bytes"),
                    )
                    if new_draft.get("id"):
                        draft["draft_id"] = new_draft["id"]
                except Exception as pub_err:
                    print(f"[WARN] Could not refresh Publora draft after feedback: {pub_err}")

            USER_DRAFTS_CACHE[chat_id] = draft

            # Re-enviar paquete completo actualizado con botones de aprobación
            approval_kb = build_approval_keyboard(
                draft.get("repo_name", "proyecto"),
                draft_id=draft.get("draft_id"),
                has_video=bool(draft.get("video_bytes")),
            )
            send_single_project_draft(
                bot_token=bot_token,
                chat_id=str(chat_id),
                repo_name=draft.get("repo_name", "proyecto"),
                post_text=draft["post"],
                first_comment=draft.get("first_comment", ""),
                carousel_script=draft.get("carousel_script", ""),
                quality_score=draft.get("quality_score", 5.0),
                model_name=draft.get("used_model") or active_provider,
                reply_markup=approval_kb,
                project_index=1,
                total_projects=1,
                pdf_bytes=draft.get("pdf_bytes"),
                pdf_qc=draft.get("pdf_qc"),
                humanizer_qc=draft.get("humanizer_qc"),
                quality_evaluated=True,
                video_bytes=draft.get("video_bytes"),
                video_metadata=draft.get("video_metadata"),
            )
        except Exception as e:
            telegram_api_request(bot_token, "sendMessage", {
                "chat_id": chat_id,
                "text": f"❌ <b>Error al aplicar feedback:</b> <i>{html.escape(str(e))}</i>",
                "parse_mode": "HTML",
            })
        return

    # 2. Comandos normales del bot
    if cmd in ["/start", "/menu", "/proyectos", "/repos"]:
        handle_menu_command(
            bot_token=bot_token,
            chat_id=chat_id,
            username=username,
            gh_token=gh_token,
        )
    elif cmd in ["/help", "/ayuda"]:
        help_text = (
            "🤖 <b>Comandos del Bot:</b>\n\n"
            "• <code>/menu</code> o <code>/proyectos</code>: Muestra tus repositorios de GitHub con botones para generar posts de portafolio y arquitectura.\n"
            "• <code>/help</code>: Muestra esta ayuda."
        )
        telegram_api_request(bot_token, "sendMessage", {
            "chat_id": chat_id,
            "text": help_text,
            "parse_mode": "HTML",
        })


def run_interactive_bot():
    """Bucle principal de ejecución del bot interactivo."""
    load_dotenv()

    # Si estamos en Render, iniciar el servidor de healthcheck en segundo plano
    if os.getenv("PORT"):
        t = threading.Thread(target=start_health_check_server, daemon=True)
        t.start()

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id_auth = os.getenv("TELEGRAM_CHAT_ID")
    username = os.getenv("GH_USERNAME")
    gh_token = os.getenv("GH_TOKEN")
    provider = os.getenv("LLM_PROVIDER") or detect_provider()

    if not bot_token:
        print("[ERROR] TELEGRAM_BOT_TOKEN es requerido en .env para iniciar el bot.")
        sys.exit(1)

    if not username:
        print("[ERROR] GH_USERNAME es requerido para saber qué repositorios listar.")
        sys.exit(1)

    if not chat_id_auth:
        print("[WARN] TELEGRAM_CHAT_ID no configurado: el bot aceptará comandos de CUALQUIER chat.")

    credentials_ok, credentials_error = validate_provider_credentials(provider)
    if not credentials_ok:
        print(f"[ERROR] {credentials_error}")
        sys.exit(1)

    print("=" * 60)
    print("🤖 Bot Interactivo de LinkedIn iniciado exitosamente.")
    print(f"📡 Escuchando mensajes para @{username} (LLM: {provider.upper()})...")
    print("💡 Comandos disponibles en Telegram: /start, /menu, /proyectos")
    print("=" * 60)

    offset = 0

    while True:
        try:
            updates_data = telegram_api_request(bot_token, "getUpdates", {
                "offset": offset,
                "timeout": 25,
                "allowed_updates": ["message", "callback_query"],
            })

            if not updates_data.get("ok"):
                time.sleep(3)
                continue

            updates = updates_data.get("result", [])
            for update in updates:
                offset = update["update_id"] + 1

                # Manejar clicks en botones de forma asíncrona
                if "callback_query" in update:
                    cb_thread = threading.Thread(
                        target=handle_callback_query,
                        kwargs={
                            "bot_token": bot_token,
                            "callback_query": update["callback_query"],
                            "gh_token": gh_token,
                            "chat_id_auth": chat_id_auth,
                        },
                        daemon=True,
                    )
                    cb_thread.start()
                    continue

                # Manejar mensajes de texto
                message = update.get("message", {})
                chat_id = message.get("chat", {}).get("id")
                raw_text = (message.get("text") or "").strip()
                cmd = parse_command(raw_text)

                # Control de autorización: ignorar en silencio a los chats no autorizados.
                # Responder revelaría que el bot existe y convierte cada mensaje ajeno en tráfico saliente.
                if not is_authorized(chat_id, chat_id_auth):
                    print(f"[WARN] Mensaje descartado de chat no autorizado: {chat_id}")
                    continue

                handle_user_text_message(
                    bot_token=bot_token,
                    chat_id=chat_id,
                    raw_text=raw_text,
                    username=username,
                    gh_token=gh_token,
                )

        except KeyboardInterrupt:
            print("\n[INFO] Bot detenido por el usuario.")
            break
        except Exception as e:
            print(f"[ERROR] Error inesperado en el bucle del bot: {e}")
            time.sleep(3)


if __name__ == "__main__":
    run_interactive_bot()
