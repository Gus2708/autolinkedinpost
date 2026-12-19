"""Punto de entrada principal para el Auto LinkedIn Post Generator (Revisión Diaria y Segmentada con Multi-LLM)."""

import argparse
import html
import os
import sys
from dotenv import load_dotenv

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from src.carousel_renderer import generate_native_carousel_pdf
from src.video_renderer import generate_technical_video
from src.github_extractor import fetch_recent_github_activity
from src.llm_client import detect_provider, validate_provider_credentials
from src.linkedin import BackendSelector
from src.post_generator import generate_posts_by_project
from src.telegram_notifier import send_telegram_project_drafts


MOCK_ACTIVITY = {
    "empresa/core-api": [
        "feat(auth): migrate token rotation from memory cache to distributed redis cluster with exponential backoff",
        "perf(db): optimize n+1 queries in workspace billing aggregation using eager loading and composite indexes",
        "fix(rate-limit): prevent race conditions in sliding window limiter under high concurrent load"
    ],
    "personal/microservices-toolkit": [
        "refactor(cqrs): implement outbox pattern to guarantee event consistency with kafka",
        "docs(arch): add c4 model diagrams for event-driven payment reconciliation service"
    ]
}


def main():
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Revisa actividad diaria en GitHub, genera posts segmentados con cualquier LLM (Gemini, OpenAI, Claude, DeepSeek, etc.) y los envía a Telegram."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Imprime los posts y sugerencias en consola sin enviar a Telegram.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Usa datos de actividad simulados para pruebas locales sin llamar a GitHub API.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=int(os.getenv("LOOKBACK_DAYS", "1")),
        help="Días hacia atrás para buscar actividad (por defecto 1 para revisión diaria).",
    )
    parser.add_argument(
        "--since",
        type=str,
        default=os.getenv("SINCE_DATE"),
        help="Fecha ISO-8601 exacta desde la que buscar actividad (ej: 2026-08-30T21:00:06Z). Sobrescribe --days si está presente.",
    )
    parser.add_argument(
        "--username",
        type=str,
        default=os.getenv("GH_USERNAME"),
        help="Nombre de usuario de GitHub.",
    )
    parser.add_argument(
        "--provider",
        type=str,
        default=os.getenv("LLM_PROVIDER"),
        help="Proveedor de LLM (gemini, openai, anthropic, deepseek, groq, openrouter, ollama, custom).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=os.getenv("LLM_MODEL"),
        help="Modelo específico de LLM a utilizar.",
    )
    parser.add_argument(
        "--lang",
        type=str,
        default="es",
        choices=["es", "en"],
        help="Idioma del contenido generado ('es' o 'en').",
    )
    parser.add_argument(
        "--no-carousel",
        action="store_true",
        help="Deshabilita la generación y exportación automática de carruseles PDF nativos.",
    )
    parser.add_argument(
        "--theme",
        "-t",
        type=str,
        default=os.getenv("CAROUSEL_THEME"),
        help="Sistema de diseño específico para los carruseles (editorial, terminal, swiss, blueprint, monograph, linear). Si se omite, rota automáticamente.",
    )
    enable_video_env = os.getenv("ENABLE_VIDEO", "").lower() in ("true", "1", "yes")
    parser.add_argument(
        "--video",
        dest="video",
        action="store_true",
        default=True if enable_video_env else False,
        help="Habilita la compilación y exportación de videos técnicos MP4 de 15-20s con Hyperframes.",
    )
    parser.add_argument(
        "--no-video",
        dest="video",
        action="store_false",
        help="Deshabilita la compilación y exportación de videos técnicos MP4.",
    )
    parser.add_argument(
        "--video-theme",
        type=str,
        default=os.getenv("VIDEO_THEME"),
        help="Sistema de diseño para el video (editorial, terminal, swiss, blueprint, monograph, linear). Si se omite, rota automáticamente.",
    )
    args = parser.parse_args()

    provider = args.provider or detect_provider()
    model_name = args.model or (os.getenv("GEMINI_MODEL") if provider.strip().lower() == "gemini" else None)

    print(f"[INFO] Proveedor LLM detectado: {provider.upper()}")

    # Validar credenciales antes de consultar GitHub: si falta la key, no tiene
    # sentido gastar requests de la API ni recorrer la cascada de modelos.
    credentials_ok, credentials_error = validate_provider_credentials(provider)
    if not credentials_ok:
        print(f"[ERROR] {credentials_error}")
        sys.exit(1)

    # 1. Obtener actividad
    if args.mock:
        print("[INFO] Usando datos de actividad simulados (--mock)...")
        activity = MOCK_ACTIVITY
    else:
        username = args.username
        if not username:
            print("[ERROR] GH_USERNAME no configurado ni pasado por argumento.")
            sys.exit(1)
        token = os.getenv("GH_TOKEN")
        if args.since:
            print(f"[INFO] Consultando actividad de GitHub para @{username} desde {args.since} (ventana dinámica de corrida previa)...")
        else:
            print(f"[INFO] Consultando actividad de GitHub para @{username} (últimos {args.days} día(s))...")
        try:
            activity = fetch_recent_github_activity(
                username=username,
                token=token,
                lookback_days=args.days,
                since=args.since,
            )
        except Exception as e:
            print(f"[ERROR] Error al recopilar actividad de GitHub: {e}")
            if not args.dry_run:
                telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
                telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID")
                if telegram_token and telegram_chat_id:
                    try:
                        from src.telegram_notifier import _send_safe_html_message
                        error_msg = (
                            "⚠️ <b>AutoLinkedInPost: Error en Ejecución Diaria</b>\n\n"
                            f"Falló la consulta de actividad de GitHub para <code>@{html.escape(username)}</code>:\n"
                            f"<code>{html.escape(str(e))}</code>\n\n"
                            "💡 <i>Verificá la validez de GH_TOKEN en los secretos de GitHub Actions.</i>"
                        )
                        _send_safe_html_message(telegram_token, telegram_chat_id, error_msg)
                    except Exception as notify_err:
                        print(f"[WARN] No se pudo enviar notificación de error a Telegram: {notify_err}")
            sys.exit(1)

    if not activity:
        if args.since:
            print(f"[INFO] No se encontró actividad técnica relevante desde {args.since}. No hay nada nuevo que publicar hoy.")
        else:
            print(f"[INFO] No se encontró actividad técnica relevante en las últimas {args.days * 24} horas. No hay nada nuevo que publicar hoy.")
        sys.exit(0)

    print(f"\n[INFO] Se encontró actividad técnica en {len(activity)} repositorio(s):")
    for repo, commits in activity.items():
        print(f"  • {repo}: {len(commits)} cambio(s) relevante(s)")

    # 2. Generar posts segmentados por cada proyecto
    print(f"\n[INFO] Generando posts segmentados [{args.lang.upper()}] con {provider.upper()}...")
    drafts = generate_posts_by_project(
        activity_by_repo=activity,
        model_name=model_name,
        language=args.lang,
        provider=provider,
    )

    for i, draft in enumerate(drafts, start=1):
        print("\n" + "=" * 55)
        print(f"📦 [{i}/{len(drafts)}] PROYECTO: {draft['repo_name']}")
        print("=" * 55)
        print("📝 POST DE LINKEDIN:")
        print(draft["post"])
        print("=" * 55)

    # 2.5 Generar carruseles PDF nativos HTML/CSS y Control de Calidad (QC)
    if not args.no_carousel:
        print("\n[INFO] Compilando carruseles multipagina nativos 4:5 (HTML/CSS) y auditando calidad visual...")
        for idx, draft in enumerate(drafts):
            script = draft.get("carousel_script")
            repo = draft.get("repo_name", "proyecto")
            if script:
                print(f"  • Renderizando carrusel nativo para {repo}...")
                pdf_bytes, _, _, qc_result = generate_native_carousel_pdf(
                    carousel_script=script,
                    project_name=repo,
                    theme_id=args.theme,
                    index_offset=idx,
                    language=args.lang,
                )
                if pdf_bytes:
                    draft["pdf_bytes"] = pdf_bytes
                    draft["pdf_qc"] = qc_result
                    draft["carousel_theme_id"] = qc_result.get("design_system")
                    size_kb = len(pdf_bytes) / 1024
                    if qc_result.get("visual_audited"):
                        score = qc_result.get("overall_score", 0.0)
                        print(f"    [OK] PDF generado y auditado (Score {score:.1f}/5.0 - {size_kb:.0f} KB)")
                    else:
                        print(f"    [OK] PDF generado, sólo validación estructural ({size_kb:.0f} KB)")
                else:
                    print(f"    [WARN] No se pudo exportar PDF para {repo}, se enviará texto.")

    # 2.6 Generar videos técnicos MP4 (Hyperframes + GSAP) si fue solicitado
    if args.video:
        print("\n[INFO] Compilando videos técnicos MP4 (Hyperframes + GSAP) para reclutadores y EMs...")
        for idx, draft in enumerate(drafts):
            repo = draft.get("repo_name", "proyecto")
            print(f"  • Renderizando video técnico para {repo}...")
            video_theme = args.video_theme or draft.get("carousel_theme_id")
            video_res = generate_technical_video(
                project_name=repo,
                commits=activity.get(repo, []),
                carousel_script=draft.get("carousel_script"),
                post_text=draft.get("post"),
                theme_id=video_theme,
                index_offset=idx,
                language=args.lang,
            )
            if video_res.get("success"):
                draft["video_bytes"] = video_res.get("video_bytes")
                draft["video_path"] = video_res.get("video_path")
                draft["video_metadata"] = video_res
                size_mb = len(draft["video_bytes"] or b"") / (1024 * 1024)
                print(f"    [OK] Video MP4 generado ({video_res.get('theme_name')} - {size_mb:.1f} MB)")
            else:
                err = video_res.get("error", "Error desconocido")
                print(f"    [WARN] No se pudo renderizar video para {repo}: {err}")

    # 2.8 Pre-crear borradores en Publora si está configurado (persistencia de carruseles en S3)
    if not args.dry_run:
        selector = BackendSelector()
        if selector.active_backend == "publora":
            print("\n[INFO] Backend Publora activo: Pre-creando borradores y subiendo carruseles a S3...")
            for draft in drafts:
                repo = draft.get("repo_name", "proyecto")
                try:
                    res = selector.create_draft(
                        text=draft.get("post", ""),
                        pdf_bytes=draft.get("pdf_bytes"),
                        video_bytes=draft.get("video_bytes"),
                    )
                    draft_id = res.get("id")
                    if draft_id:
                        draft["draft_id"] = draft_id
                        print(f"  • [OK] Borrador persistido en Publora para {repo}: ID={draft_id}")
                except Exception as e:
                    print(f"  • [WARN] Falló la pre-creación del borrador en Publora para {repo}: {e}")
        else:
            print(f"\n[WARN] Backend activo es '{selector.active_backend}' (Publora no activo). Los carruseles PDF no se persistirán para aprobación desacoplada.")

    # 3. Enviar a Telegram
    if args.dry_run:
        print("\n[INFO] Modo --dry-run activado: No se envían mensajes a Telegram.")
    else:
        telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
        telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID")
        if not telegram_token or not telegram_chat_id:
            print("[WARN] TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID no configurados. Omitiendo envío.")
        else:
            print(f"\n[INFO] Enviando {len(drafts)} borrador(es) individual(es) a Telegram...")
            success = send_telegram_project_drafts(
                bot_token=telegram_token,
                chat_id=telegram_chat_id,
                drafts=drafts,
            )
            if success:
                print("[SUCCESS] ¡Todos los borradores fueron enviados exitosamente a Telegram!")
            else:
                print("[WARN] Algunos borradores no pudieron ser enviados a Telegram.")


if __name__ == "__main__":
    main()
