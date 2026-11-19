import os

from config.settings import *  # noqa: F401,F403

SITE_NAME = "zdcrm"

STATICFILES_DIRS[0] = BASE_DIR / "storage" / SITE_NAME

# Secrets come from the environment (server .env), never from this file.
SMARTFLO_TOKEN = os.getenv("SMARTFLO_TOKEN", "")

UNFOLD["SITE_TITLE"] = "ZD CRM Admin"
UNFOLD["SITE_HEADER"] = "ZD CRM"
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
        "50":  "#FFF5E6",
        "100": "#FFE8C4",
        "200": "#FFD48A",
        "300": "#FFBF52",
        "400": "#FFA629",  # Base primary color
        "500": "#E6951F",
        "600": "#CC7A15",
        "700": "#995F10",
        "800": "#66440B",
        "900": "#332A06",
        "950": "#1A1503",
    }
}

LEAD_AGENT_WEBHOOK_URL = os.getenv("LEAD_AGENT_WEBHOOK_URL", "https://zerodalali.life/api/crm-webhook/lead-agent")
LEAD_AGENT_WEBHOOK_TOKEN = os.getenv("LEAD_AGENT_WEBHOOK_TOKEN", "")

SEND_SMS_WEBHOOK_URL = os.getenv("SEND_SMS_WEBHOOK_URL", "https://zerodalali.life/api/crm-webhook/send-sms")
SEND_SMS_WEBHOOK_TOKEN = os.getenv("SEND_SMS_WEBHOOK_TOKEN", "")
