def mask_mobile(value: str | None) -> str:
    """
    Global privacy rule:
    Never expose raw mobile values in admin/UI text surfaces.
    Always render as 8 asterisks + last 2 digits.
    """
    text = str(value or "")
    digits = "".join(ch for ch in text if ch.isdigit())
    last_two = digits[-2:] if len(digits) >= 2 else (digits or "**")
    return f"********{last_two}"

