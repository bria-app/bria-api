"""The look of every email of bria. Tables and inline styles: mail apps know little else.

The breeze is an animated GIF because Gmail removes CSS animations.
"""
from __future__ import annotations

from html import escape

from app.config import settings

FONT = "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"


def page(*, preview: str, title: str, body: str, foot: str) -> str:
    web = escape(settings.web_url.rstrip("/"), quote=True)
    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark"><meta name="supported-color-schemes" content="dark"><title>{title}</title></head>
<body style="margin:0;padding:0;background:#0d0e11;">
<div style="display:none;max-height:0;overflow:hidden;">{preview}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#0d0e11"><tr><td align="center" style="padding:28px 14px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#121317" style="max-width:480px;border-radius:28px;overflow:hidden;">
<tr><td style="padding:32px 32px 0;{FONT}font-size:28px;font-weight:800;letter-spacing:-1px;color:#f4f5f7;">br<span style="color:#f5b83d;">ia.</span></td></tr>
<tr><td style="padding:28px 32px 0;{FONT}font-size:30px;line-height:1.12;font-weight:800;letter-spacing:-0.8px;color:#f4f5f7;">{title}</td></tr>
{body}
<tr><td style="padding:22px 32px 0;{FONT}font-size:14px;line-height:1.6;color:#a4a9b3;">{foot}</td></tr>
<tr><td style="padding:18px 0 0;line-height:0;font-size:0;"><img src="{web}/correo/brisa.gif" width="480" alt="" style="display:block;width:100%;height:auto;border:0;"></td></tr>
</table>
<p style="margin:18px 0 0;{FONT}font-size:12px;color:#7d828d;">Hecho en Lima para las MYPE del Perú.</p>
</td></tr></table></body></html>"""
