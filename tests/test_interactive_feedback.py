import pytest

def test_build_approval_keyboard_structure():
    from src.telegram_notifier import build_approval_keyboard

    kb = build_approval_keyboard(repo_name='user/repo-api', draft_id='draft-1')
    assert 'inline_keyboard' in kb
    buttons = kb['inline_keyboard'][0]
    assert len(buttons) == 2
    
    pub_btn = buttons[0]
    feed_btn = buttons[1]
    assert 'Publicar' in pub_btn['text']
    assert pub_btn['callback_data'].startswith('publi_')
    assert ('Feedback' in feed_btn['text'] or 'Ajustar' in feed_btn['text'])
    assert feed_btn['callback_data'].startswith('feedb_')

def test_build_approval_keyboard_truncates_long_names_under_telegram_limit():
    from src.telegram_notifier import build_approval_keyboard

    long_repo = 'a' * 100
    kb = build_approval_keyboard(repo_name=long_repo)
    cb_pub = kb['inline_keyboard'][0][0]['callback_data']
    cb_feed = kb['inline_keyboard'][0][1]['callback_data']
    
    # Telegram limit for callback_data is 64 bytes
    assert len(cb_pub.encode('utf-8')) <= 64
    assert len(cb_feed.encode('utf-8')) <= 64
    assert cb_pub.startswith('publi_')
    assert cb_feed.startswith('feedb_')


def test_build_approval_keyboard_preserves_full_draft_id_uuid():
    from src.telegram_notifier import build_approval_keyboard

    uuid_draft_id = "12345678-1234-5678-1234-567812345678"  # 36 chars
    assert len(uuid_draft_id) == 36
    kb = build_approval_keyboard(repo_name="my/repo", draft_id=uuid_draft_id)
    cb_pub = kb["inline_keyboard"][0][0]["callback_data"]
    cb_feed = kb["inline_keyboard"][0][1]["callback_data"]

    assert cb_pub == f"publi_draft_{uuid_draft_id}"
    assert cb_feed == f"feedb_draft_{uuid_draft_id}"
    assert len(cb_pub.encode("utf-8")) <= 64
    assert len(cb_feed.encode("utf-8")) <= 64


def test_build_approval_keyboard_triangulation_ids_and_batch_send():
    from unittest.mock import patch
    from src.telegram_notifier import build_approval_keyboard, send_telegram_project_drafts

    # 24-char Mongo/CUID style ID
    cuid_id = "clh1234567890abcdef12345"  # 24 chars
    kb_24 = build_approval_keyboard("repo", draft_id=cuid_id)
    assert kb_24["inline_keyboard"][0][0]["callback_data"] == f"publi_draft_{cuid_id}"
    assert len(kb_24["inline_keyboard"][0][0]["callback_data"].encode("utf-8")) <= 64

    # 55-char exact boundary ID (already with draft_ prefix)
    boundary_id = "draft_" + ("x" * 49)  # 55 chars
    kb_55 = build_approval_keyboard("repo", draft_id=boundary_id)
    assert kb_55["inline_keyboard"][0][0]["callback_data"] == f"publi_{boundary_id}"
    assert len(kb_55["inline_keyboard"][0][0]["callback_data"].encode("utf-8")) == 61  # 6 + 55 = 61 <= 64

    # > 55 chars truncated to 55 to strictly guarantee <= 64 bytes
    long_id = "draft_" + ("y" * 80)
    kb_long = build_approval_keyboard("repo", draft_id=long_id)
    assert kb_long["inline_keyboard"][0][0]["callback_data"] == f"publi_{long_id[:55]}"
    assert len(kb_long["inline_keyboard"][0][0]["callback_data"].encode("utf-8")) <= 64

    # Verify send_telegram_project_drafts binds draft_id into keyboard
    drafts = [
        {"repo_name": "org/repo", "post": "Test post", "draft_id": "draft_abc_123"}
    ]
    with patch("src.telegram_notifier.send_single_project_draft") as mock_send:
        mock_send.return_value = True
        send_telegram_project_drafts("token", "12345", drafts)
        mock_send.assert_called_once()
        call_kwargs = mock_send.call_args.kwargs
        reply_markup = call_kwargs["reply_markup"]
        assert reply_markup["inline_keyboard"][0][0]["callback_data"] == "publi_draft_abc_123"



def test_refine_post_with_feedback_signature_and_prompt():
    from src.post_generator import refine_post_with_feedback
    from unittest.mock import patch

    original = 'Post original sobre Redis cache'
    feedback = 'Hace enfasis en latencia p99 de 60ms y quita el Redlock'

    with patch('src.post_generator.generate_llm_text') as mock_llm:
        mock_llm.return_value = ('Post refinado con p99 60ms', 'anthropic/claude-sonnet-4.5')
        res = refine_post_with_feedback(
            original_post=original,
            user_feedback=feedback,
            repo_name='user/repo-api'
        )
        assert res['post'] == 'Post refinado con p99 60ms'
        assert res['used_model'] == 'anthropic/claude-sonnet-4.5'
        prompt_arg = mock_llm.call_args.kwargs.get("prompt") or mock_llm.call_args[0][0]
        assert 'Hace enfasis en latencia p99 de 60ms' in prompt_arg
        assert 'Post original sobre Redis cache' in prompt_arg

def test_refine_post_with_feedback_runs_humanizer_qc():
    from src.post_generator import refine_post_with_feedback
    from unittest.mock import patch

    with patch('src.post_generator.generate_llm_text') as mock_llm:
        mock_llm.return_value = ('Post refinado limpio sin slop', 'anthropic/claude-sonnet-4.5')
        res = refine_post_with_feedback(
            original_post='Original',
            user_feedback='Ajustalo',
            repo_name='user/repo'
        )
        assert 'humanizer_qc' in res
        assert 'score' in res['humanizer_qc'] or 'passed' in res['humanizer_qc']

def test_handle_approval_callback_publish():
    from bot import handle_approval_callback, USER_DRAFTS_CACHE
    from unittest.mock import MagicMock, patch

    chat_id = 999
    USER_DRAFTS_CACHE[chat_id] = {
        'repo_name': 'test/repo',
        'post': 'Contenido del post para LinkedIn',
    }

    with patch('bot.BackendSelector') as mock_bs, patch('bot.telegram_api_request') as mock_tg:
        mock_instance = MagicMock()
        mock_instance.publish.return_value = {'status': 'published', 'raw': {'postGroupId': 'post-abc'}}
        mock_bs.return_value = mock_instance

        handle_approval_callback(
            bot_token='fake_token',
            chat_id=chat_id,
            callback_id='cb_1',
            action='publi',
            target_id='test_repo'
        )

        # Verify publish called with draft text and pdf_bytes
        mock_instance.publish.assert_called_once_with(text='Contenido del post para LinkedIn', pdf_bytes=None)
        # Verify telegram notification sent
        assert any('publicado' in str(call).lower() for call in mock_tg.call_args_list)


def test_handle_approval_callback_publish_with_carousel_pdf():
    from bot import handle_approval_callback, USER_DRAFTS_CACHE
    from unittest.mock import MagicMock, patch

    chat_id = 998
    dummy_pdf = b'%PDF-1.4 dummy'
    USER_DRAFTS_CACHE[chat_id] = {
        'repo_name': 'test/repo',
        'post': 'Post con carrusel',
        'pdf_bytes': dummy_pdf,
    }

    with patch('bot.BackendSelector') as mock_bs, patch('bot.telegram_api_request') as mock_tg:
        mock_instance = MagicMock()
        mock_instance.publish.return_value = {'status': 'published', 'raw': {'postGroupId': 'post-123'}}
        mock_bs.return_value = mock_instance

        handle_approval_callback(
            bot_token='fake_token',
            chat_id=chat_id,
            callback_id='cb_1b',
            action='publi',
            target_id='test_repo'
        )

        mock_instance.publish.assert_called_once_with(text='Post con carrusel', pdf_bytes=dummy_pdf)
        assert any('carrusel' in str(call).lower() for call in mock_tg.call_args_list)


def test_handle_approval_callback_dispatches_publish_draft():
    from bot import handle_approval_callback, USER_DRAFTS_CACHE
    from unittest.mock import MagicMock, patch

    chat_id = 999
    USER_DRAFTS_CACHE.pop(chat_id, None)  # Stateless Render: cache is empty

    with patch('bot.BackendSelector') as mock_bs, patch('bot.telegram_api_request') as mock_tg:
        mock_instance = MagicMock()
        mock_instance.active_backend = "publora"
        mock_instance.publish_draft.return_value = {
            'status': 'published',
            'backend': 'publora',
            'id': 'post_group_xyz',
            'raw': {'postGroupId': 'post_group_xyz'},
        }
        mock_bs.return_value = mock_instance

        handle_approval_callback(
            bot_token='fake_token',
            chat_id=chat_id,
            callback_id='cb_draft_1',
            action='publi',
            target_id='draft_post_group_xyz',
            message_text=None,
        )

        mock_instance.publish_draft.assert_called_once_with('post_group_xyz')
        mock_instance.publish.assert_not_called()
        # Verify success message sent with post ID and carousel confirmation
        sent_messages = [str(call) for call in mock_tg.call_args_list]
        assert any('post_group_xyz' in msg for msg in sent_messages)
        assert any('carrusel' in msg.lower() or 'pdf' in msg.lower() for msg in sent_messages)


def test_handle_approval_callback_draft_404_falls_back_to_publish():
    from bot import handle_approval_callback, USER_DRAFTS_CACHE
    from unittest.mock import MagicMock, patch

    chat_id = 991
    USER_DRAFTS_CACHE[chat_id] = {
        'repo_name': 'test/repo',
        'post': 'Fallback post content',
        'pdf_bytes': b'%PDF-fallback',
    }

    with patch('bot.BackendSelector') as mock_bs, patch('bot.telegram_api_request') as mock_tg:
        mock_instance = MagicMock()
        mock_instance.active_backend = "publora"
        # publish_draft fails with 404
        mock_instance.publish_draft.side_effect = Exception("HTTP 404 Not Found")
        mock_instance.publish.return_value = {
            'status': 'published',
            'backend': 'publora',
            'id': 'fallback_pub_id',
        }
        mock_bs.return_value = mock_instance

        handle_approval_callback(
            bot_token='fake_token',
            chat_id=chat_id,
            callback_id='cb_fail_1',
            action='publi',
            target_id='draft_expired_123',
            message_text=None,
        )

        # Verified publish_draft was attempted first
        mock_instance.publish_draft.assert_called_once_with('expired_123')
        # And fallback publish was executed with available content
        mock_instance.publish.assert_called_once_with(text='Fallback post content', pdf_bytes=b'%PDF-fallback')
        # Success message indicates published post ID
        sent_messages = [str(call) for call in mock_tg.call_args_list]
        assert any('fallback_pub_id' in msg for msg in sent_messages)




def test_handle_approval_callback_feedback():
    from bot import handle_approval_callback, USER_DRAFTS_CACHE, AWAITING_FEEDBACK_CACHE
    from unittest.mock import patch

    chat_id = 888
    USER_DRAFTS_CACHE[chat_id] = {
        'repo_name': 'test/repo',
        'post': 'Contenido original',
    }

    with patch('bot.telegram_api_request') as mock_tg:
        handle_approval_callback(
            bot_token='fake_token',
            chat_id=chat_id,
            callback_id='cb_2',
            action='feedb',
            target_id='test_repo'
        )

        assert chat_id in AWAITING_FEEDBACK_CACHE
        assert AWAITING_FEEDBACK_CACHE[chat_id]['post'] == 'Contenido original'
        # Verify prompt sent to user
        assert any('feedback' in str(call).lower() for call in mock_tg.call_args_list)

def test_handle_user_text_message_applies_feedback():
    from bot import handle_user_text_message, USER_DRAFTS_CACHE, AWAITING_FEEDBACK_CACHE
    from unittest.mock import MagicMock, patch

    chat_id = 777
    AWAITING_FEEDBACK_CACHE[chat_id] = {
        'repo_name': 'test/my-repo',
        'post': 'Post original sobre Redis',
        'first_comment': 'Comentario',
        'carousel_script': '',
        'language': 'es',
    }

    with patch('bot.refine_post_with_feedback') as mock_refine, patch('bot.send_single_project_draft') as mock_send:
        mock_refine.return_value = {
            'post': 'Post ajustado con 60ms',
            'used_model': 'anthropic/claude-sonnet-4.5',
            'humanizer_qc': {'overall_score': 5.0, 'passed': True},
            'repo_name': 'test/my-repo',
            'language': 'es',
        }
        mock_send.return_value = True

        handle_user_text_message(
            bot_token='fake_token',
            chat_id=chat_id,
            raw_text='Agrega metricas de p99',
        )

        assert chat_id not in AWAITING_FEEDBACK_CACHE
        assert USER_DRAFTS_CACHE[chat_id]['post'] == 'Post ajustado con 60ms'
        mock_refine.assert_called_once()
        mock_send.assert_called_once()

def test_handle_user_text_message_cancellation():
    from bot import handle_user_text_message, AWAITING_FEEDBACK_CACHE
    from unittest.mock import patch

    chat_id = 555
    AWAITING_FEEDBACK_CACHE[chat_id] = {'post': 'Draft'}

    with patch('bot.telegram_api_request') as mock_tg:
        handle_user_text_message(
            bot_token='fake_token',
            chat_id=chat_id,
            raw_text='/cancelar',
        )

        assert chat_id not in AWAITING_FEEDBACK_CACHE
        assert any('cancelados' in str(call).lower() for call in mock_tg.call_args_list)


def test_handle_user_text_message_multi_round_feedback():
    from bot import handle_user_text_message, USER_DRAFTS_CACHE, AWAITING_FEEDBACK_CACHE
    from unittest.mock import patch

    chat_id = 444
    USER_DRAFTS_CACHE[chat_id] = {'post': 'V1'}
    AWAITING_FEEDBACK_CACHE[chat_id] = {'post': 'V1', 'repo_name': 'test/repo'}

    with patch('bot.refine_post_with_feedback') as mock_refine, patch('bot.send_single_project_draft'):
        # Round 1
        mock_refine.return_value = {'post': 'V2', 'used_model': 'LLM', 'repo_name': 'test/repo'}
        handle_user_text_message(bot_token='fake_token', chat_id=chat_id, raw_text='Hazlo mas corto')
        assert USER_DRAFTS_CACHE[chat_id]['post'] == 'V2'

        # User triggers feedback again
        AWAITING_FEEDBACK_CACHE[chat_id] = USER_DRAFTS_CACHE[chat_id]

        # Round 2
        mock_refine.return_value = {'post': 'V3 (Final)', 'used_model': 'LLM', 'repo_name': 'test/repo'}
        handle_user_text_message(bot_token='fake_token', chat_id=chat_id, raw_text='Agrega metricas')
        assert USER_DRAFTS_CACHE[chat_id]['post'] == 'V3 (Final)'


def test_handle_approval_callback_extracts_post_when_cache_empty():
    from bot import handle_approval_callback, USER_DRAFTS_CACHE
    from unittest.mock import MagicMock, patch

    chat_id = 111
    USER_DRAFTS_CACHE.pop(chat_id, None)

    raw_msg = (
        "Proyecto: user/repo\n"
        "POST DE LINKEDIN (Toca para copiar):\n"
        "Post extraido directamente del mensaje de Telegram\n"
        "#Tech"
    )

    with patch('bot.BackendSelector') as mock_bs, patch('bot.telegram_api_request') as mock_tg:
        mock_instance = MagicMock()
        mock_instance.publish.return_value = {'status': 'published', 'raw': {'postGroupId': 'post-xyz'}}
        mock_bs.return_value = mock_instance

        handle_approval_callback(
            bot_token='fake_token',
            chat_id=chat_id,
            callback_id='cb_3',
            action='publi',
            target_id='user_repo',
            message_text=raw_msg,
        )

        mock_instance.publish.assert_called_once()
        published_text = mock_instance.publish.call_args.kwargs.get('text') or mock_instance.publish.call_args[0][0]
        assert 'Post extraido directamente' in published_text


def test_poll_publora_status_confirmed_published():
    from bot import poll_publora_status
    from unittest.mock import MagicMock, patch

    mock_selector = MagicMock()
    mock_selector.get_post_status.return_value = {
        "status": "published",
        "postGroupId": "grp_test_99",
        "posts": [{"platform": "linkedin", "status": "published", "postedId": "urn:li:share:12345"}],
    }

    with patch('bot.telegram_api_request') as mock_tg:
        mock_tg.return_value = {"ok": True}
        res = poll_publora_status(
            bot_token="token_xyz",
            chat_id=123,
            post_group_id="grp_test_99",
            message_id=456,
            has_carousel=True,
            max_attempts=1,
            poll_interval=0,
            selector=mock_selector,
        )

        assert res["status"] == "published"
        assert res["posted_id"] == "urn:li:share:12345"
        mock_tg.assert_called_once()
        called_method = mock_tg.call_args[0][1]
        assert called_method == "editMessageText"
        sent_text = mock_tg.call_args[0][2]["text"]
        assert "CONFIRMADO EN VIVO" in sent_text
        assert "urn:li:share:12345" in sent_text
        assert "Carrusel" in sent_text


def test_poll_publora_status_failure():
    from bot import poll_publora_status
    from unittest.mock import MagicMock, patch

    mock_selector = MagicMock()
    mock_selector.get_post_status.return_value = {
        "status": "failed",
        "postGroupId": "grp_fail_88",
        "error": "LinkedIn token expired",
    }

    with patch('bot.telegram_api_request') as mock_tg:
        mock_tg.return_value = {"ok": True}
        res = poll_publora_status(
            bot_token="token_xyz",
            chat_id=123,
            post_group_id="grp_fail_88",
            message_id=456,
            has_carousel=False,
            max_attempts=1,
            poll_interval=0,
            selector=mock_selector,
        )

        assert res["status"] == "failed"
        assert "LinkedIn token expired" in str(res.get("error"))
        sent_text = mock_tg.call_args[0][2]["text"]
        assert "Error al publicar" in sent_text
        assert "LinkedIn token expired" in sent_text


def test_poll_publora_status_timeout():
    from bot import poll_publora_status
    from unittest.mock import MagicMock, patch

    mock_selector = MagicMock()
    mock_selector.get_post_status.return_value = {
        "status": "scheduled",
        "postGroupId": "grp_time_77",
    }

    with patch('bot.telegram_api_request') as mock_tg:
        mock_tg.return_value = {"ok": True}
        res = poll_publora_status(
            bot_token="token_xyz",
            chat_id=123,
            post_group_id="grp_time_77",
            message_id=456,
            has_carousel=True,
            max_attempts=2,
            poll_interval=0,
            selector=mock_selector,
        )

        assert res["status"] == "timeout"
        sent_text = mock_tg.call_args[0][2]["text"]
        assert "continúa procesándose" in sent_text


def test_poll_plan_covers_publora_staggered_schedule():
    """Cruza el scheduler real de Publora con el planificador del sondeo.

    El defecto original vivía en la grieta entre ambos: el scheduler programaba a
    +1min y escalonaba +3min por post, mientras el sondeo usaba una ventana fija
    de 90s. Ningún test tocaba los dos a la vez, así que nadie lo vio.
    """
    from datetime import datetime, timezone
    from bot import POLL_INTERVAL_SECONDS, parse_scheduled_time, resolve_poll_plan
    from src.linkedin.clients.publora import (
        get_next_available_scheduled_time,
        reset_scheduled_time_tracker,
    )

    reset_scheduled_time_tracker()
    legacy_window_seconds = 18 * 5.0  # la ventana fija que se reemplazó
    last_delay = 0.0

    for slot in range(3):
        scheduled_at = get_next_available_scheduled_time()
        now = datetime.now(timezone.utc)
        last_delay = (parse_scheduled_time(scheduled_at) - now).total_seconds()

        initial_wait, attempts = resolve_poll_plan(scheduled_at, now=now)
        window_end = initial_wait + attempts * POLL_INTERVAL_SECONDS

        # No gastar requests antes de que Publora tenga algo que entregar.
        assert initial_wait >= last_delay - POLL_INTERVAL_SECONDS, (
            f"slot {slot}: el sondeo arranca antes del horario programado"
        )
        # Y seguir vivo un margen real después del horario.
        assert window_end >= last_delay + 120, (
            f"slot {slot}: la ventana expira demasiado pronto ({window_end:.0f}s "
            f"para un post programado a +{last_delay:.0f}s)"
        )

    # Deja escrito por qué existe este fix: la ventana fija ni llegaba al horario
    # del tercer post de la tanda.
    assert legacy_window_seconds < last_delay


def test_poll_publora_status_confirms_every_staggered_slot():
    """Con reloj virtual, los tres posts de una tanda llegan a confirmarse."""
    from datetime import datetime, timezone
    from unittest.mock import patch
    from bot import parse_scheduled_time, poll_publora_status
    from src.linkedin.clients.publora import (
        get_next_available_scheduled_time,
        reset_scheduled_time_tracker,
    )

    reset_scheduled_time_tracker()
    publora_lag_seconds = 60.0  # demora de Publora en entregar tras el horario

    for slot in range(3):
        scheduled_at = get_next_available_scheduled_time()
        delay = (parse_scheduled_time(scheduled_at) - datetime.now(timezone.utc)).total_seconds()
        publish_at = delay + publora_lag_seconds
        clock = {"t": 0.0}

        class VirtualClockSelector:
            """Reporta 'published' sólo una vez que el reloj pasó el horario real."""

            def get_post_status(self, post_group_id):
                if clock["t"] >= publish_at:
                    return {
                        "status": "published",
                        "posts": [{"status": "published", "postedId": f"urn:li:share:{slot}"}],
                    }
                return {"status": "scheduled", "posts": []}

        def advance(seconds):
            clock["t"] += seconds

        with patch("bot.telegram_api_request", return_value={"ok": True}):
            res = poll_publora_status(
                bot_token="token_xyz",
                chat_id=123,
                post_group_id=f"grp_slot_{slot}",
                message_id=456,
                scheduled_at=scheduled_at,
                selector=VirtualClockSelector(),
                sleeper=advance,
            )

        assert res["status"] == "published", (
            f"slot {slot}: programado a +{delay:.0f}s, el sondeo expiró sin confirmar"
        )
        assert res["posted_id"] == f"urn:li:share:{slot}"


def test_poll_plan_falls_back_to_grace_window_without_schedule():
    """Sin horario conocido no hay espera inicial, pero el margen sigue siendo mayor
    que la ventana fija anterior."""
    from bot import POLL_GRACE_SECONDS, POLL_INTERVAL_SECONDS, resolve_poll_plan

    initial_wait, attempts = resolve_poll_plan(None)

    assert initial_wait == 0.0
    assert attempts * POLL_INTERVAL_SECONDS >= POLL_GRACE_SECONDS
    assert attempts * POLL_INTERVAL_SECONDS > 18 * 5.0

    # Un horario ilegible se degrada igual, sin reventar.
    assert resolve_poll_plan("no-es-una-fecha") == (initial_wait, attempts)


def test_format_api_error_extracts_json_detail():
    from bot import format_api_error
    import requests
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.json.return_value = {"message": "Monthly post limit reached (15/15)"}
    err = requests.exceptions.HTTPError("403 Client Error", response=resp)

    formatted = format_api_error(err)
    assert "Monthly post limit reached (15/15)" in formatted
    assert "403 Client Error" in formatted


def test_format_api_error_fallback_plain():
    from bot import format_api_error
    err = ValueError("Invalid parameter")
    assert format_api_error(err) == "Invalid parameter"


def test_format_api_error_redacts_presigned_upload_url():
    """El PUT del carrusel va a una URL prefirmada de S3: su firma no puede llegar al chat."""
    from bot import format_api_error
    import requests
    from unittest.mock import MagicMock

    presigned = (
        "https://publora-media.s3.amazonaws.com/carrusel.pdf"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20260912%2Fus-east-1%2Fs3%2Faws4_request"
        "&X-Amz-Signature=fe5f80f77d5fa3beca038a248ff027d0445342fe2855ddc963176630326b778e"
    )
    resp = MagicMock()
    resp.json.side_effect = ValueError("no es JSON")
    resp.text = "<Error><Code>SignatureDoesNotMatch</Code></Error>"
    err = requests.exceptions.HTTPError(
        f"403 Client Error: Forbidden for url: {presigned}", response=resp
    )

    formatted = format_api_error(err)

    assert "X-Amz-Signature" not in formatted
    assert "X-Amz-Credential" not in formatted
    assert "AKIAIOSFODNN7EXAMPLE" not in formatted
    assert "[redactado]" in formatted
    # Lo que sí sirve para diagnosticar se conserva.
    assert "403 Client Error" in formatted
    assert "publora-media.s3.amazonaws.com/carrusel.pdf" in formatted
    assert "SignatureDoesNotMatch" in formatted


def test_redact_sensitive_urls_leaves_clean_text_untouched():
    from bot import redact_sensitive_urls

    plain = "No se pudo programar el borrador grp_123 (backend publora)."
    assert redact_sensitive_urls(plain) == plain
    # Una URL sin query no se toca.
    assert redact_sensitive_urls("https://api.publora.com/api/v1/get-post/grp_1") == (
        "https://api.publora.com/api/v1/get-post/grp_1"
    )


def test_handle_approval_callback_publish_with_video_mp4():
    from bot import handle_approval_callback, USER_DRAFTS_CACHE
    from unittest.mock import MagicMock, patch

    chat_id = 997
    dummy_video = b'\x00\x00\x00\x20ftypmp42'
    USER_DRAFTS_CACHE[chat_id] = {
        'repo_name': 'test/video-repo',
        'post': 'Post con video MP4',
        'video_bytes': dummy_video,
    }

    with patch('bot.BackendSelector') as mock_bs, patch('bot.telegram_api_request') as mock_tg:
        mock_instance = MagicMock()
        mock_instance.publish.return_value = {'status': 'published', 'raw': {'postGroupId': 'post-vid-123'}}
        mock_bs.return_value = mock_instance

        handle_approval_callback(
            bot_token='fake_token',
            chat_id=chat_id,
            callback_id='cb_vid',
            action='publi',
            target_id='test_repo'
        )

        mock_instance.publish.assert_called_once_with(text='Post con video MP4', pdf_bytes=None, video_bytes=dummy_video)
        assert any('video' in str(call).lower() for call in mock_tg.call_args_list)


def test_build_approval_keyboard_video_button_variants():
    from src.telegram_notifier import build_approval_keyboard

    # Case 1: has_video=False -> Generar Video
    kb_no_vid = build_approval_keyboard("owner/repo", draft_id="draft_123", has_video=False)
    assert len(kb_no_vid["inline_keyboard"]) == 2
    vid_btn_1 = kb_no_vid["inline_keyboard"][1][0]
    assert vid_btn_1["text"] == "🎬 Generar Video"
    assert vid_btn_1["callback_data"] == "vid_draft_123"
    assert len(vid_btn_1["callback_data"].encode("utf-8")) <= 64

    # Case 2: has_video=True -> Regenerar Video
    kb_with_vid = build_approval_keyboard("owner/repo", draft_id="draft_123", has_video=True)
    vid_btn_2 = kb_with_vid["inline_keyboard"][1][0]
    assert vid_btn_2["text"] == "🎬 Regenerar Video"
    assert vid_btn_2["callback_data"] == "vid_draft_123"


def test_handle_video_callback_success(tmp_path, monkeypatch):
    import bot
    from unittest.mock import MagicMock, patch

    chat_id = 1001
    bot.USER_DRAFTS_CACHE[chat_id] = {
        "repo_name": "test/video-proj",
        "post": "Post content for project",
        "carousel_script": "Slide 1...",
        "language": "es",
    }

    dummy_video_bytes = b"\x00\x00\x00\x20ftypmp42" + b"\x00" * 50
    mock_video_res = {
        "success": True,
        "video_bytes": dummy_video_bytes,
        "theme_name": "Swiss Grid",
        "duration": 22.0,
    }

    with patch("bot.shutil.which", return_value="/usr/bin/tool"), \
         patch("bot.telegram_api_request") as mock_tg, \
         patch("bot.generate_technical_video", return_value=mock_video_res) as mock_gen, \
         patch("bot.send_telegram_video", return_value=True) as mock_send_vid:

        bot.handle_video_callback(
            bot_token="token_xyz",
            chat_id=chat_id,
            callback_id="cb_vid_1",
            target_id="test_video-proj",
            message_text="Proyecto [1/1]: test/video-proj\n<pre>Post content</pre>",
        )

        mock_gen.assert_called_once()
        assert mock_gen.call_args.kwargs["project_name"] == "test/video-proj"

        mock_send_vid.assert_called_once()
        call_kwargs = mock_send_vid.call_args.kwargs
        assert call_kwargs["video_bytes"] == dummy_video_bytes
        assert "video_test_video-proj.mp4" in call_kwargs["filename"]
        assert "Swiss Grid" in call_kwargs["caption"]

        # Cache must be updated with video_bytes
        assert bot.USER_DRAFTS_CACHE[chat_id].get("video_bytes") == dummy_video_bytes


def test_handle_video_callback_failure(monkeypatch):
    import bot
    from unittest.mock import patch

    chat_id = 1002
    bot.USER_DRAFTS_CACHE[chat_id] = {
        "repo_name": "test/fail-proj",
        "post": "Post text",
    }

    mock_fail_res = {
        "success": False,
        "error": "Hyperframes CLI timeout",
    }

    with patch("bot.shutil.which", return_value="/usr/bin/tool"), \
         patch("bot.telegram_api_request") as mock_tg, \
         patch("bot.generate_technical_video", return_value=mock_fail_res), \
         patch("bot.send_telegram_video") as mock_send_vid:

        bot.handle_video_callback(
            bot_token="token_xyz",
            chat_id=chat_id,
            callback_id="cb_fail",
            target_id="test_fail-proj",
        )

        mock_send_vid.assert_not_called()
        # Must notify user about failure
        fail_calls = [c for c in mock_tg.call_args_list if "No se pudo generar el video" in str(c)]
        assert len(fail_calls) > 0


def test_handle_callback_query_routes_vid(monkeypatch):
    import bot
    from unittest.mock import MagicMock, patch

    mock_handle_vid = MagicMock()
    monkeypatch.setattr("bot.handle_video_callback", mock_handle_vid)

    cb_query = {
        "id": "cb_query_999",
        "chat_instance": "inst_1",
        "message": {
            "chat": {"id": 12345},
            "message_id": 44,
            "text": "Proyecto [1/1]: my/repo\n<pre>Hello</pre>",
        },
        "data": "vid_draft_555",
    }

    bot.handle_callback_query(
        bot_token="bot_token_test",
        callback_query=cb_query,
        chat_id_auth=None,
    )

    mock_handle_vid.assert_called_once()
    assert mock_handle_vid.call_args.kwargs["target_id"] == "draft_555"
    assert mock_handle_vid.call_args.kwargs["chat_id"] == 12345


def test_refine_post_with_feedback_respects_generate_llm_text_signature(monkeypatch):
    import inspect
    from src.llm_client import generate_llm_text
    from src.post_generator import refine_post_with_feedback

    sig = inspect.signature(generate_llm_text)
    captured_kwargs = {}

    def strict_mock(*args, **kwargs):
        # Raises TypeError immediately if any invalid kwarg (like model_name or timeout) is passed
        sig.bind(*args, **kwargs)
        captured_kwargs.update(kwargs)
        return "Refined clean post.", "mock-model"

    monkeypatch.setattr("src.post_generator.generate_llm_text", strict_mock)
    res = refine_post_with_feedback(
        original_post="Original post",
        user_feedback="Make it sharper",
        repo_name="example-org/sample-repo",
        model_name="anthropic/claude-sonnet-5",
        language="en",
        provider="openrouter",
    )
    assert res["post"] == "Refined clean post."
    assert captured_kwargs["model"] == "anthropic/claude-sonnet-5"
    assert "model_name" not in captured_kwargs
    assert "timeout" not in captured_kwargs


def test_handle_feedback_message_invalidates_stale_publora_draft(monkeypatch):
    import bot
    from unittest.mock import MagicMock

    chat_id = 987654
    bot.AWAITING_FEEDBACK_CACHE[chat_id] = {
        "repo_name": "example-org/sample-repo",
        "post": "Old post",
        "draft_id": "stale_draft_001",
        "language": "en",
    }

    fake_selector = MagicMock()
    fake_selector.active_backend = "publora"
    fake_selector.create_draft.return_value = {"id": "fresh_draft_002"}

    monkeypatch.setattr("bot.BackendSelector", lambda: fake_selector)
    monkeypatch.setattr("bot.telegram_api_request", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(
        "bot.refine_post_with_feedback",
        lambda **kw: {"post": "New refined post", "used_model": "mock-model", "humanizer_qc": {"passed": True, "overall_score": 5.0}},
    )
    sent = {}
    monkeypatch.setattr("bot.send_single_project_draft", lambda **kw: sent.update(kw) or True)

    bot.handle_user_text_message("tok", chat_id, "Tighten the hook")
    assert bot.USER_DRAFTS_CACHE[chat_id]["draft_id"] == "fresh_draft_002"
    assert bot.USER_DRAFTS_CACHE[chat_id]["post"] == "New refined post"
    assert sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "publi_draft_fresh_draft_002"
    bot.USER_DRAFTS_CACHE.pop(chat_id, None)


def test_handle_video_callback_reports_missing_system_tools(monkeypatch):
    import bot

    messages = []
    monkeypatch.setattr("bot.shutil.which", lambda name: None)
    monkeypatch.setattr(
        "bot.telegram_api_request",
        lambda token, method, payload=None: messages.append((method, payload)) or {"ok": True},
    )

    bot.handle_video_callback("tok", 111, "cb1", "example-org_sample-repo")
    assert any(
        m == "sendMessage" and "no está disponible en este entorno" in p.get("text", "")
        for m, p in messages
    )



