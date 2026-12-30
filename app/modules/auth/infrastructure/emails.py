"""The emails bria sends about an account. Tables and inline styles: mail apps know little else.

The breeze is an animated GIF because Gmail removes CSS animations. Without images the email still
reads whole: the code is text.
"""
from __future__ import annotations

from html import escape

from app.config import settings
from app.modules.auth.application.codes import MINUTES, CodeEmail, CodePurpose
from app.shared.infrastructure.email.brevo import send_email

_FONT = "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"


def _page(*, preview: str, title: str, body: str, foot: str) -> str:
    web = escape(settings.web_url.rstrip("/"), quote=True)
    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark"><meta name="supported-color-schemes" content="dark"><title>{title}</title></head>
<body style="margin:0;padding:0;background:#0d0e11;">
<div style="display:none;max-height:0;overflow:hidden;">{preview}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#0d0e11"><tr><td align="center" style="padding:28px 14px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#121317" style="max-width:480px;border-radius:28px;overflow:hidden;">
<tr><td style="padding:32px 32px 0;{_FONT}font-size:28px;font-weight:800;letter-spacing:-1px;color:#f4f5f7;">br<span style="color:#f5b83d;">ia.</span></td></tr>
<tr><td style="padding:28px 32px 0;{_FONT}font-size:30px;line-height:1.12;font-weight:800;letter-spacing:-0.8px;color:#f4f5f7;">{title}</td></tr>
{body}
<tr><td style="padding:22px 32px 0;{_FONT}font-size:14px;line-height:1.6;color:#a4a9b3;">{foot}</td></tr>
<tr><td style="padding:18px 0 0;line-height:0;font-size:0;"><img src="{web}/correo/brisa.gif" width="480" alt="" style="display:block;width:100%;height:auto;border:0;"></td></tr>
</table>
<p style="margin:18px 0 0;{_FONT}font-size:12px;color:#7d828d;">Hecho en Lima para las MYPE del Perú.</p>
</td></tr></table></body></html>"""


def _first_name(name: str) -> str:
    return (name.split() or [""])[0][:30]


def send_code(email: CodeEmail) -> bool:
    login = email.purpose is CodePurpose.LOGIN
    shown = f"{email.code[:3]} {email.code[3:]}"
    first = _first_name(email.name)
    why = "para entrar a bria" if login else "para cambiar tu contraseña"
    warning = "Nadie de bria te pedirá este código. Si no lo pediste, ignora este correo: tu cuenta sigue igual."
    # One piece of text, no spaces inside: a tap selects it whole and it pastes clean.
    body = f"""<tr><td style="padding:12px 32px 0;{_FONT}font-size:16px;line-height:1.55;color:#c9cdd4;">Escríbelo en la pantalla que dejaste abierta {why}.</td></tr>
<tr><td style="padding:24px 32px 0;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
<td align="center" bgcolor="#f5b83d" style="border-radius:20px;padding:22px 8px;font-family:'SF Mono',Menlo,Consolas,monospace;font-size:40px;line-height:1;font-weight:800;letter-spacing:8px;color:#141414;">{email.code}</td>
</tr></table></td></tr>
<tr><td style="padding:14px 32px 0;{_FONT}font-size:14px;color:#f5b83d;">Vence en {MINUTES} minutos y sirve una sola vez.</td></tr>"""
    title = f"{escape(first)}, aquí está tu código" if first else "Aquí está tu código"
    return send_email(
        to=email.to, name=email.name,
        subject=f"{shown} es tu código de bria",
        html=_page(preview=f"Úsalo {why}. Vence en {MINUTES} minutos.", title=title, body=body, foot=warning),
        text=f"Tu código {why}: {email.code}\nVence en {MINUTES} minutos y sirve una sola vez.\n\n{warning}\n",
    )


def send_password_changed(to: str, name: str) -> bool:
    """So the owner finds out if it was somebody else."""
    line = "Acabas de elegir una contraseña nueva. Cerramos las demás sesiones abiertas de tu cuenta."
    warning = "¿No fuiste tú? Entra a bria, toca «¿Olvidaste tu contraseña?» y elige otra ahora mismo. Cambia también la de tu correo."
    body = f'<tr><td style="padding:12px 32px 0;{_FONT}font-size:16px;line-height:1.55;color:#c9cdd4;">{line}</td></tr>'
    return send_email(
        to=to, name=name, subject="Tu contraseña de bria cambió",
        html=_page(preview=line, title="Tu contraseña cambió", body=body, foot=warning),
        text=f"{line}\n\n{warning}\n",
    )
