from django.core.validators import RegexValidator


ten_digit_mobile_validator = RegexValidator(
    regex=r"^\d{10}$",
    message="Enter a valid 10-digit mobile number.",
)
