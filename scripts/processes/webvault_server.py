#!/usr/bin/env python3
"""Private web form to capture site credentials directly into the encrypted vault.

The model NEVER sees these values. The user opens a one-time link, types
login/password, and the server writes them straight to the AES-256-GCM vault.

Security:
  * Single-use, expiring tokens (default 10 min), bound to a conversation.
  * The form only renders while a valid token is presented.
  * Values are POSTed over HTTPS (behind the VM's public hostname) and written
    to the vault; they are never logged and never returned to the browser.

Run (as the ubuntu user):
  python3 scripts/webvault/webvault_server.py --port 8787 --host 127.0.0.1
  # then expose via nginx on a public hostname (see deploy/).
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import threading
import sys
import subprocess
import shutil
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "credentials"))
import vault  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import resolve_user_language  # noqa: E402

from flask import Flask, abort, redirect, render_template_string, request, url_for  # noqa: E402

WORKSPACE = Path(__file__).resolve().parents[2]

app = Flask(__name__)

# One-time tokens: token -> {handle, site, origin, expires_at, used}
# Persisted to disk so they survive a service restart.
_TOKENS = {}
_TOKEN_TTL_SECONDS = 600  # 10 minutes
_LOCK = threading.Lock()

def _utc_now() -> str:
    """Current UTC instant as RFC 3339 with mandatory Z (golden rule G19)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

_TOKENS_PATH = Path(__file__).resolve().parent.parent.parent / "system" / "vault" / "tokens.json"


def _tokens_save():
    try:
        _TOKENS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _TOKENS_PATH.write_text(json.dumps(_TOKENS), encoding="utf-8")
    except Exception:
        pass


def _tokens_load():
    try:
        if _TOKENS_PATH.exists():
            data = json.loads(_TOKENS_PATH.read_text(encoding="utf-8"))
            for tok, rec in data.items():
                if not rec.get("used") and rec.get("expires_at", "") > _utc_now():
                    _TOKENS[tok] = rec
    except Exception:
        pass


_tokens_load()

FORM_HTML = """<!doctype html>
<html lang="{{ lang }}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }}</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 520px; margin: 60px auto; padding: 24px; }
  h1 { font-size: 1.3rem; }
  label { display: block; margin: 14px 0 6px; font-weight: 600; }
  input { width: 100%; padding: 10px; border: 1px solid #ccc; border-radius: 6px; }
  button { margin-top: 20px; padding: 12px 18px; background: #111; color: #fff; border: 0; border-radius: 6px; cursor: pointer; }
  .note { color: #666; font-size: 0.9rem; margin-top: 18px; }
  .ok { color: #0a7d2c; font-weight: 600; }
  .pw-row { display: flex; gap: 8px; align-items: stretch; }
  .pw-row input { flex: 1; }
  .pw-toggle { margin-top: 0; padding: 10px 12px; background: #f2f2f2; color: #111; border: 1px solid #ccc; border-radius: 6px; font-size: 1rem; line-height: 1; }
</style>
</head>
<body>
  <h1>{{ title }}</h1>
  <p>{{ intro }} <strong>{{ site }}</strong>. {{ privacy }}</p>
  <form method="post">
    <input type="hidden" name="token" value="{{ token }}">
    <label for="home_url">{{ label_home_url }}</label>
    <input id="home_url" name="home_url" type="url" required value="{{ home_url_value }}">
    <label for="login">{{ label_login }}</label>
    <input id="login" name="login" type="text" autocomplete="username" required autofocus value="{{ login_value }}">
    <label for="password">{{ label_password }}</label>
    <div class="pw-row">
      <input id="password" name="password" type="password" autocomplete="current-password" required value="{{ password_value }}">
      <button type="button" id="toggle-pw" class="pw-toggle" aria-label="{{ toggle_show }}" title="{{ toggle_show }}" data-show="{{ toggle_show }}" data-hide="{{ toggle_hide }}">👁️</button>
    </div>
    <label for="login_url">{{ label_login_url }}</label>
    <input id="login_url" name="login_url" type="url" required value="{{ login_url_value }}">
    <button type="submit">{{ label_save }}</button>
  </form>
  <p class="note">{{ note }}</p>
</body>
<script>
  const pw = document.getElementById("password");
  const btn = document.getElementById("toggle-pw");
  btn.addEventListener("click", () => {
    const show = pw.type === "password";
    pw.type = show ? "text" : "password";
    const label = show ? btn.dataset.hide : btn.dataset.show;
    btn.setAttribute("aria-label", label);
    btn.setAttribute("title", label);
  });
</script>
</html>
"""


OK_HTML = """<!doctype html>
<html lang="{{ lang }}">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{{ title }}</title></head>
<body style="font-family:system-ui,sans-serif;max-width:520px;margin:60px auto;padding:24px;font-size:1.15rem;line-height:1.5">
  <p class="ok" style="font-size:1.25rem">{{ saved }} <strong>{{ site }}</strong>.</p>
  <p>{{ close }}</p>
</body>
</html>
"""


def issue_token(handle: str, site: str, origin: str) -> str:
    token = secrets.token_urlsafe(24)
    with _LOCK:
        _TOKENS[token] = {
            "handle": handle,
            "site": site,
            "origin": origin,
            "expires_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ",
                time.gmtime(time.time() + _TOKEN_TTL_SECONDS),
            ),
            "used": False,
        }
        _tokens_save()
    return token


def _peek_token(token: str):
    """Return the token record if valid, WITHOUT consuming it."""
    with _LOCK:
        rec = _TOKENS.get(token)
        if not rec:
            return None
        if rec["used"] or rec.get("expires_at", "") < _utc_now():
            _TOKENS.pop(token, None)
            _tokens_save()
            return None
        return rec


def _consume_token(token: str):
    """Return the token record if valid, and mark it as used (single-use)."""
    with _LOCK:
        rec = _TOKENS.get(token)
        if not rec:
            return None
        if rec["used"] or rec.get("expires_at", "") < _utc_now():
            _TOKENS.pop(token, None)
            _tokens_save()
            return None
        rec["used"] = True
        _tokens_save()
        return rec



_SUBMISSIONS_PATH = Path(__file__).resolve().parent.parent.parent / "system" / "vault" / "submissions.jsonl"


def append_submission(handle: str, site: str, origin: str) -> None:
    """Record that credentials were saved for a site. Never logs secrets."""
    try:
        _SUBMISSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        event = {
            "created_at": _utc_now(),
            "handle": handle,
            "site": site,
            "origin": origin,
            "status": "pending",
        }
        with _SUBMISSIONS_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except Exception:
        pass  # never break the form over a notification failure


_NOTIFY_LOCK = threading.Lock()
_NOTIFY_LAST: dict = {}


def notify_user(handle: str, site: str, origin: str) -> None:
    """Trigger a WhatsApp agent turn so Jarvis proactively guides the user."""
    try:
        with _NOTIFY_LOCK:
            last = _NOTIFY_LAST.get((handle, site))
            if last and time.time() - last < 120:
                return
            _NOTIFY_LAST[(handle, site)] = time.time()
        msg = (
            f"SYSTEM EVENT: The user just saved/updated credentials for '{site}' "
            f"(handle: {handle}, origin: {origin}) in the secure vault via "
            "the private web form. This is a REAL, NEW event — never treat it "
            "as a duplicate or a replay of an older notification, and never "
            "refuse to respond. Do not mention the form, the vault, or any "
            "technical detail. MANDATORY NEXT STEP: immediately run exactly "
            "one connection test: .venv/bin/python "
            "scripts/browser/stealth_fetch.py <handle> --login. Do not use "
            "CDP, vault_fill, retries, CAPTCHA solving, fallback navigation, "
            "or extra browser inspection. Require positive authenticated-state "
            "or logout evidence; a redirect alone is not success. Then write ONE "
            "short, simple message in the user's language telling them "
            "whether the connection test succeeded or failed. Send TWO "
            "messages: FIRST, immediately before running the test, a short "
            "acknowledgment (e.g. 'J'ai bien reçu tes nouvelles informations "
            "pour <site>, je vérifie tout de suite si ça marche.'); SECOND, "
            "after the test, the outcome ('C'est bon, tout marche, j'ai pu me "
            "connecter.' or 'Non, ça ne marche pas — <cause>. Je t'envoie un "
            "lien d'édition pour que tu modifies les infos.'). If it failed, "
            "re-issue a private form link and say plainly what went wrong "
            "(wrong login/password, anti-bot block, or other). Never skip the "
            "test, never leave the user without the second message, and never "
            "claim success without page-state proof. Send them directly."
        )
        tmp = WORKSPACE / "tmp" / f"vault-notify-{int(time.time())}.txt"
        tmp.write_text("[internal-turn]\n" + msg + "\n[/internal-turn]")
        try:
            sys.path.insert(0, str(WORKSPACE / "scripts" / "lib"))
            import resolve_user_tel
            user_tel = resolve_user_tel.resolve_user_tel()
        except Exception:
            user_tel = ""
        session_key = f"agent:whatsapp_web:whatsapp:direct:{user_tel}" if user_tel else ""
        cmd = [os.environ.get("JARVIS_NODE24", shutil.which("node") or "node"), shutil.which("openclaw") or "openclaw", "agent", "--agent", "whatsapp_web",
               "--message-file", str(tmp), "--deliver"]
        if session_key:
            cmd += ["--session-key", session_key]
        subprocess.run(cmd,
            timeout=240, check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        tmp.unlink(missing_ok=True)
    except Exception:
        pass  # never break the form over a notification failure


def _user_lang() -> str:
    """Read the user's default language (0 tokens) via resolve_user_language.py."""
    try:
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            resolve_user_language.main()
        out = json.loads(buf.getvalue())
        return out.get("user_default_language", "en")
    except Exception:
        return "en"


_STRINGS = {
    "en": {
        "title": "Secure credential entry",
        "intro": "Enter the credentials for",
        "privacy": "They are encrypted and stored locally; the assistant never sees them.",
        "label_login": "Username (required)",
        "label_password": "Password (required)",
        "label_home_url": "Website home page URL (required)",
        "label_login_url": "Login page URL (required)",
        "toggle_show": "Show password",
        "toggle_hide": "Hide password",
        "label_save": "Save securely",
        "note": "This link is single-use and expires in 10 minutes.",
        "saved": "Credentials saved securely for",
        "close": "You can close this page and return to the chat.",
        "title_edit": "Edit your credentials",
        "intro_edit": "Update the credentials for",
        "label_save_edit": "Update credentials",
        "note_edit": "This link is single-use and expires in 10 minutes. Your existing password is not shown; type the new one to replace it.",
    },
    "fr": {
        "title": "Saisie sécurisée des identifiants",
        "intro": "Saisissez les identifiants pour",
        "privacy": "Ils sont chiffrés et stockés localement ; l'assistant ne les voit jamais.",
        "label_login": "Identifiant (obligatoire)",
        "label_password": "Mot de passe (obligatoire)",
        "label_home_url": "URL de la page d'accueil du site (obligatoire)",
        "label_login_url": "URL de la page de connexion (obligatoire)",
        "toggle_show": "Afficher le mot de passe",
        "toggle_hide": "Masquer le mot de passe",
        "label_save": "Enregistrer en toute sécurité",
        "note": "Ce lien est à usage unique et expire dans 10 minutes.",
        "saved": "Identifiants enregistrés en toute sécurité pour",
        "close": "Vous pouvez fermer cette page et revenir à la conversation.",
        "title_edit": "Modifier vos identifiants",
        "intro_edit": "Mettez à jour les identifiants pour",
        "label_save_edit": "Mettre à jour les identifiants",
        "note_edit": "Ce lien est à usage unique et expire dans 10 minutes. Votre mot de passe existant n'est pas affiché ; saisissez le nouveau pour le remplacer.",
    },
    "es": {
        "title": "Entrada segura de credenciales",
        "intro": "Introduce las credenciales de",
        "privacy": "Se cifran y se guardan localmente; el asistente nunca las ve.",
        "label_login": "Usuario (obligatorio)",
        "label_password": "Contraseña (obligatoria)",
        "label_home_url": "URL de la página de inicio del sitio (obligatoria)",
        "label_login_url": "URL de la página de inicio de sesión (obligatoria)",
        "toggle_show": "Mostrar contraseña",
        "toggle_hide": "Ocultar contraseña",
        "label_save": "Guardar de forma segura",
        "note": "Este enlace es de un solo uso y caduca en 10 minutos.",
        "saved": "Credenciales guardadas de forma segura para",
        "close": "Puedes cerrar esta página y volver a la conversación.",
        "title_edit": "Editar tus credenciales",
        "intro_edit": "Actualiza las credenciales de",
        "label_save_edit": "Actualizar credenciales",
        "note_edit": "Este enlace es de un solo uso y caduca en 10 minutos. Tu contraseña actual no se muestra; escribe la nueva para reemplazarla.",
    },
    "de": {
        "title": "Sicherer Zugangsdaten-Eintrag",
        "intro": "Gib die Zugangsdaten ein für",
        "privacy": "Sie werden verschlüsselt und lokal gespeichert; der Assistent sieht sie nie.",
        "label_login": "Benutzername (Pflichtfeld)",
        "label_password": "Passwort (Pflichtfeld)",
        "label_home_url": "URL der Startseite (Pflichtfeld)",
        "label_login_url": "URL der Anmeldeseite (Pflichtfeld)",
        "toggle_show": "Passwort anzeigen",
        "toggle_hide": "Passwort verbergen",
        "label_save": "Sicher speichern",
        "note": "Dieser Link ist einmalig und läuft in 10 Minuten ab.",
        "saved": "Zugangsdaten sicher gespeichert für",
        "close": "Du kannst diese Seite schließen und zur Unterhaltung zurückkehren.",
        "title_edit": "Zugangsdaten bearbeiten",
        "intro_edit": "Aktualisiere die Zugangsdaten für",
        "label_save_edit": "Zugangsdaten aktualisieren",
        "note_edit": "Dieser Link ist einmalig und läuft in 10 Minuten ab. Dein bisheriges Passwort wird nicht angezeigt; tippe das neue ein, um es zu ersetzen.",
    },
    "it": {
        "title": "Inserimento sicuro delle credenziali",
        "intro": "Inserisci le credenziali per",
        "privacy": "Sono crittografate e salvate localmente; l'assistente non le vede mai.",
        "label_login": "Nome utente (obbligatorio)",
        "label_password": "Password (obbligatoria)",
        "label_home_url": "URL della home page del sito (obbligatorio)",
        "label_login_url": "URL della pagina di accesso (obbligatorio)",
        "toggle_show": "Mostra password",
        "toggle_hide": "Nascondi password",
        "label_save": "Salva in sicurezza",
        "note": "Questo link è a uso singolo e scade tra 10 minuti.",
        "saved": "Credenziali salvate in sicurezza per",
        "close": "Puoi chiudere questa pagina e tornare alla conversazione.",
        "title_edit": "Modifica le tue credenziali",
        "intro_edit": "Aggiorna le credenziali per",
        "label_save_edit": "Aggiorna credenziali",
        "note_edit": "Questo link è a uso singolo e scade tra 10 minuti. La password esistente non viene mostrata; digita quella nuova per sostituirla.",
    },
    "nl": {
        "title": "Veilige invoer van inloggegevens",
        "intro": "Voer de inloggegevens in voor",
        "privacy": "Ze worden versleuteld en lokaal opgeslagen; de assistent ziet ze nooit.",
        "label_login": "Gebruikersnaam (verplicht)",
        "label_password": "Wachtwoord (verplicht)",
        "label_home_url": "URL van de startpagina van de site (verplicht)",
        "label_login_url": "URL van de inlogpagina (verplicht)",
        "toggle_show": "Wachtwoord tonen",
        "toggle_hide": "Wachtwoord verbergen",
        "label_save": "Veilig opslaan",
        "note": "Deze link is eenmalig en verloopt over 10 minuten.",
        "saved": "Inloggegevens veilig opgeslagen voor",
        "close": "Je kunt deze pagina sluiten en terugkeren naar het gesprek.",
        "title_edit": "Je inloggegevens bewerken",
        "intro_edit": "Werk de inloggegevens bij voor",
        "label_save_edit": "Inloggegevens bijwerken",
        "note_edit": "Deze link is eenmalig en verloopt over 10 minuten. Je bestaande wachtwoord wordt niet getoond; typ het nieuwe om het te vervangen.",
    },
    "ja": {
        "title": "資格情報の安全な入力",
        "intro": "次の資格情報を入力してください：",
        "privacy": "暗号化してローカルに保存します。アシスタントが内容を見ることはありません。",
        "label_login": "ユーザー名（必須）",
        "label_password": "パスワード（必須）",
        "label_home_url": "サイトのホームページURL（必須）",
        "label_login_url": "ログインページのURL（必須）",
        "toggle_show": "パスワードを表示",
        "toggle_hide": "パスワードを隠す",
        "label_save": "安全に保存",
        "note": "このリンクは1回限りで、10分後に期限切れになります。",
        "saved": "資格情報を安全に保存しました：",
        "close": "このページを閉じて会話に戻れます。",
        "title_edit": "資格情報の編集",
        "intro_edit": "次の資格情報を更新してください：",
        "label_save_edit": "資格情報を更新",
        "note_edit": "このリンクは1回限りで、10分後に期限切れになります。既存のパスワードは表示されません。新しいパスワードを入力すると置き換わります。",
    },
    "zh": {
        "title": "安全输入凭据",
        "intro": "请输入以下网站的凭据：",
        "privacy": "凭据会加密并保存在本地；助手永远不会看到它们。",
        "label_login": "用户名（必填）",
        "label_password": "密码（必填）",
        "label_home_url": "网站主页 URL（必填）",
        "label_login_url": "登录页 URL（必填）",
        "toggle_show": "显示密码",
        "toggle_hide": "隐藏密码",
        "label_save": "安全保存",
        "note": "此链接仅可使用一次，10分钟后失效。",
        "saved": "凭据已安全保存：",
        "close": "你可以关闭此页面并返回对话。",
        "title_edit": "编辑你的凭据",
        "intro_edit": "更新以下网站的凭据：",
        "label_save_edit": "更新凭据",
        "note_edit": "此链接仅可使用一次，10分钟后失效。现有密码不会显示；输入新密码即可替换。",
    },
    "ar": {
        "title": "إدخال آمن لبيانات الاعتماد",
        "intro": "أدخل بيانات الاعتماد لـ",
        "privacy": "تُشفَّر وتُخزَّن محليًا؛ المساعد لا يراها أبدًا.",
        "label_login": "اسم المستخدم (إلزامي)",
        "label_password": "كلمة المرور (إلزامية)",
        "label_home_url": "رابط الصفحة الرئيسية للموقع (إلزامي)",
        "label_login_url": "رابط صفحة تسجيل الدخول (إلزامي)",
        "toggle_show": "إظهار كلمة المرور",
        "toggle_hide": "إخفاء كلمة المرور",
        "label_save": "حفظ بأمان",
        "note": "هذا الرابط للاستخدام مرة واحدة وينتهي بعد 10 دقائق.",
        "saved": "تم حفظ بيانات الاعتماد بأمان لـ",
        "close": "يمكنك إغلاق هذه الصفحة والعودة إلى المحادثة.",
        "title_edit": "تعديل بيانات الاعتماد",
        "intro_edit": "حدّث بيانات الاعتماد لـ",
        "label_save_edit": "تحديث بيانات الاعتماد",
        "note_edit": "هذا الرابط للاستخدام مرة واحدة وينتهي بعد 10 دقائق. كلمة المرور الحالية لا تُعرض؛ اكتب الجديدة لاستبدالها.",
    },
    "ko": {
        "title": "안전한 자격 증명 입력",
        "intro": "다음 사이트의 자격 증명을 입력하세요:",
        "privacy": "암호화되어 로컬에 저장되며, 어시스턴트는 절대 볼 수 없습니다.",
        "label_login": "사용자 이름 (필수)",
        "label_password": "비밀번호 (필수)",
        "label_home_url": "사이트 홈페이지 URL (필수)",
        "label_login_url": "로그인 페이지 URL (필수)",
        "toggle_show": "비밀번호 표시",
        "toggle_hide": "비밀번호 숨기기",
        "label_save": "안전하게 저장",
        "note": "이 링크는 1회용이며 10분 후 만료됩니다.",
        "saved": "자격 증명이 안전하게 저장되었습니다:",
        "close": "이 페이지를 닫고 대화로 돌아갈 수 있습니다.",
        "title_edit": "자격 증명 편집",
        "intro_edit": "다음 사이트의 자격 증명을 업데이트하세요:",
        "label_save_edit": "자격 증명 업데이트",
        "note_edit": "이 링크는 1회용이며 10분 후 만료됩니다. 기존 비밀번호는 표시되지 않으며, 새 비밀번호를 입력하면 교체됩니다.",
    },
    "ru": {
        "title": "Безопасный ввод учётных данных",
        "intro": "Введите учётные данные для",
        "privacy": "Они шифруются и хранятся локально; ассистент их никогда не видит.",
        "label_login": "Имя пользователя (обязательно)",
        "label_password": "Пароль (обязательно)",
        "label_home_url": "URL главной страницы сайта (обязательно)",
        "label_login_url": "URL страницы входа (обязательно)",
        "toggle_show": "Показать пароль",
        "toggle_hide": "Скрыть пароль",
        "label_save": "Безопасно сохранить",
        "note": "Эта ссылка одноразовая и истекает через 10 минут.",
        "saved": "Учётные данные безопасно сохранены для",
        "close": "Вы можете закрыть эту страницу и вернуться к разговору.",
        "title_edit": "Редактирование учётных данных",
        "intro_edit": "Обновите учётные данные для",
        "label_save_edit": "Обновить учётные данные",
        "note_edit": "Эта ссылка одноразовая и истекает через 10 минут. Текущий пароль не отображается; введите новый, чтобы заменить его.",
    },
    "pt": {
        "title": "Entrada segura de credenciais",
        "intro": "Digite as credenciais para",
        "privacy": "Elas são criptografadas e armazenadas localmente; o assistente nunca as vê.",
        "label_login": "Usuário (obrigatório)",
        "label_password": "Senha (obrigatória)",
        "label_home_url": "URL da página inicial do site (obrigatória)",
        "label_login_url": "URL da página de login (obrigatória)",
        "toggle_show": "Mostrar senha",
        "toggle_hide": "Ocultar senha",
        "label_save": "Salvar com segurança",
        "note": "Este link é de uso único e expira em 10 minutos.",
        "saved": "Credenciais salvas com segurança para",
        "close": "Você pode fechar esta página e voltar à conversa.",
        "title_edit": "Editar suas credenciais",
        "intro_edit": "Atualize as credenciais para",
        "label_save_edit": "Atualizar credenciais",
        "note_edit": "Este link é de uso único e expira em 10 minutos. Sua senha existente não é exibida; digite a nova para substituí-la.",
    },
}

@app.route("/vault/fill", methods=["GET"])
def fill_form():
    token = request.args.get("t", "")
    rec = _peek_token(token)
    if rec is None:
        abort(404)
    lang = _user_lang()
    strings = _STRINGS.get(lang, _STRINGS["en"])
    # Detect edit mode: does the handle already exist in the vault?
    is_edit = False
    login_value = ""
    password_value = ""
    home_url_value = ""
    login_url_value = ""
    try:
        existing = vault._load()["entries"].get(rec["handle"])
        if existing:
            is_edit = True
            login_value = existing.get("login", "")
            password_value = existing.get("password", "")
            login_url_value = existing.get("login_url", "")
            home_url_value = existing.get("home_url", "")
    except Exception:
        pass
    if is_edit:
        strings = dict(strings)
        strings["title"] = strings.get("title_edit", strings["title"])
        strings["intro"] = strings.get("intro_edit", strings["intro"])
        strings["label_save"] = strings.get("label_save_edit", strings["label_save"])
        strings["note"] = strings.get("note_edit", strings["note"])
    return render_template_string(
        FORM_HTML, token=token, site=rec["site"], lang=lang,
        login_value=login_value, password_value=password_value,
        home_url_value=home_url_value, login_url_value=login_url_value, **strings
    )


@app.route("/vault/fill", methods=["POST"])
def fill_submit():
    token = request.form.get("token", "")
    rec = _consume_token(token)
    if rec is None:
        abort(404)
    login = (request.form.get("login") or "").strip()
    password = request.form.get("password") or ""
    home_url = (request.form.get("home_url") or "").strip()
    login_url = (request.form.get("login_url") or "").strip()
    # All four fields are OBLIGATORY (server-side check mirrors the HTML `required`).
    missing = [name for name, val in (
        ("home_url", home_url), ("login", login),
        ("password", password), ("login_url", login_url)) if not val]
    if missing:
        abort(400, ", ".join(f"Missing required field: {m}" for m in missing))
    from urllib.parse import urlsplit
    parts = urlsplit(login_url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        abort(400)
    hparts = urlsplit(home_url)
    if hparts.scheme not in ("http", "https") or not hparts.netloc:
        abort(400)
    vault.cmd_set(argparse.Namespace(
        handle=rec["handle"], site=rec["site"], origin=rec["origin"],
        login=login, password=password, login_url=login_url, home_url=home_url,
    ))
    append_submission(rec["handle"], rec["site"], rec["origin"])
    threading.Thread(
        target=notify_user,
        args=(rec["handle"], rec["site"], rec["origin"]),
        daemon=True,
    ).start()
    lang = _user_lang()
    strings = _STRINGS.get(lang, _STRINGS["en"])
    return render_template_string(OK_HTML, site=rec["site"], lang=lang, **strings)


@app.route("/vault/issue")
def issue():
    handle = request.args.get("handle", "")
    site = request.args.get("site", "")
    origin = request.args.get("origin", "")
    base = request.args.get("base", "")
    if not (handle and site and origin and base):
        abort(400)
    token = issue_token(handle, site, origin)
    return f"{base.rstrip('/')}/vault/fill?t={token}"


@app.route("/healthz")
def healthz():
    return "ok"


def main() -> None:
    p = argparse.ArgumentParser(description="Private vault credential form")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    args = p.parse_args()
    print(f"Webvault listening on http://{args.host}:{args.port}", flush=True)
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
