import os

from config.settings import *  # noqa: F401,F403

SITE_NAME = "ktcrm"

STATICFILES_DIRS[0] = BASE_DIR / "storage" / SITE_NAME

# Secrets come from the environment (server .env), never from this file.
SMARTFLO_TOKEN = os.getenv("SMARTFLO_TOKEN", "")


UNFOLD["SITE_TITLE"] = "KT CRM Admin - TEST v2"
UNFOLD["SITE_HEADER"] = "KT CRM TEST v2"
UNFOLD["SITE_ICON"] = f"/static/{SITE_NAME}/logo.png"
UNFOLD["SITE_FAVICONS"] = [
    {
        "href": f"/static/{SITE_NAME}/favicon.ico",
        "rel": "icon",
        "type": "image/x-icon",
    },
]

UNFOLD.setdefault("COLORS", {})
UNFOLD["COLORS"] = {
    "primary": {
        "50":  "#FCFEEB",
        "100": "#F8FDD0",
        "200": "#F2FAA8",
        "300": "#EAF67A",
        "400": "#DFF04F",
        "500": "#D6F236",
        "600": "#BDD923",
        "700": "#98AF1B",
        "800": "#748516",
        "900": "#4D590F",
        "950": "#2A3107",
    }
}

LEAD_AGENT_WEBHOOK_URL = os.getenv("LEAD_AGENT_WEBHOOK_URL", "https://kwik.trade/api/crm-webhook/lead-agent")
LEAD_AGENT_WEBHOOK_TOKEN = os.getenv("LEAD_AGENT_WEBHOOK_TOKEN", "")

SEND_SMS_WEBHOOK_URL = os.getenv("SEND_SMS_WEBHOOK_URL", "https://kwik.trade/api/crm-webhook/send-sms")
SEND_SMS_WEBHOOK_TOKEN = os.getenv("SEND_SMS_WEBHOOK_TOKEN", "")