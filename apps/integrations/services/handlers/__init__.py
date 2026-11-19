from apps.integrations.constants import WebhookSource
from apps.integrations.services.base_handler import BaseWebhookHandler
from apps.integrations.services.handlers.web_handler import (
    CustomerLoginWebhookHandler,
    FailedFTDWebhookHandler,
    FTDWebhookHandler,
    WebSignupWebhookHandler,
)

_HANDLERS: dict[str, BaseWebhookHandler] = {
    WebhookSource.WEB: WebSignupWebhookHandler(),
    WebhookSource.FTD: FTDWebhookHandler(),
    WebhookSource.FAILED_FTD: FailedFTDWebhookHandler(),
    WebhookSource.CUSTOMER_LOGIN: CustomerLoginWebhookHandler(),
}


def get_handler(source: str) -> BaseWebhookHandler:
    return _HANDLERS[source]
