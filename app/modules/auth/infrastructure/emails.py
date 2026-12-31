"""The emails bria sends about an account. Without images they still read whole: the code is text."""
from __future__ import annotations

from html import escape

from app.modules.auth.application.codes import MINUTES, CodeEmail, CodePurpose
from app.shared.infrastructure.email.brevo import send_email
from app.shared.infrastructure.email.layout import FONT, page

def _first_name(name: str) -> str:
    return (name.split() or [""])[0][:30]


def send_code(email: CodeEmail) -> bool:
    login = email.purpose is CodePurpose.LOGIN
    shown = f"{email.code[:3]} {email.code[3:]}"
    first = _first_name(email.name)
    why = "para entrar a bria" if login else "para cambiar tu contraseña"
    warning = "Nadie de bria te pedirá este código. Si no lo pediste, ignora este correo: tu cuenta sigue igual."
    # One piece of text, no spaces inside: a tap selects it whole and it pastes clean.
    body = f"""<tr><td style="padding:12px 32px 0;{FONT}font-size:16px;line-height:1.55;color:#c9cdd4;">Escríbelo en la pantalla que dejaste abierta {why}.</td></tr>
<tr><td style="padding:24px 32px 0;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
<td align="center" bgcolor="#f5b83d" style="border-radius:20px;padding:22px 8px;font-family:'SF Mono',Menlo,Consolas,monospace;font-size:40px;line-height:1;font-weight:800;letter-spacing:8px;color:#141414;">{email.code}</td>
</tr></table></td></tr>
<tr><td style="padding:14px 32px 0;{FONT}font-size:14px;color:#f5b83d;">Vence en {MINUTES} minutos y sirve una sola vez.</td></tr>"""
    title = f"{escape(first)}, aquí está tu código" if first else "Aquí está tu código"
    return send_email(
        to=email.to, name=email.name,
        subject=f"{shown} es tu código de bria",
        html=page(preview=f"Úsalo {why}. Vence en {MINUTES} minutos.", title=title, body=body, foot=warning),
        text=f"Tu código {why}: {email.code}\nVence en {MINUTES} minutos y sirve una sola vez.\n\n{warning}\n",
    )


def send_password_changed(to: str, name: str) -> bool:
    """So the owner finds out if it was somebody else."""
    line = "Acabas de elegir una contraseña nueva. Cerramos las demás sesiones abiertas de tu cuenta."
    warning = "¿No fuiste tú? Entra a bria, toca «¿Olvidaste tu contraseña?» y elige otra ahora mismo. Cambia también la de tu correo."
    body = f'<tr><td style="padding:12px 32px 0;{FONT}font-size:16px;line-height:1.55;color:#c9cdd4;">{line}</td></tr>'
    return send_email(
        to=to, name=name, subject="Tu contraseña de bria cambió",
        html=page(preview=line, title="Tu contraseña cambió", body=body, foot=warning),
        text=f"{line}\n\n{warning}\n",
    )
