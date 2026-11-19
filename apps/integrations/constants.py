from django.db import models


class WebhookSource(models.TextChoices):
    WEB = "WEB", "Web"
    FTD = "FTD", "FTD"
    FAILED_FTD = "FAILED_FTD", "Failed FTD"
    CUSTOMER_LOGIN = "CUSTOMER_LOGIN", "Customer Login"
    SMARTFLO = "SMARTFLO", "Smartflo"


class WebhookStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    SUCCESS = "SUCCESS", "Success"
    FAILED = "FAILED", "Failed"
