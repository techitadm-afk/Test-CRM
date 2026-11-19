from django.db import models


class LeadStage(models.TextChoices):
    START = "ACC_PENDING", "ACC_PENDING"
    PROGRESS = "ACC_CREATED", "ACC_CREATED"
    STOP = "FTD_DONE", "FTD_DONE"


class LeadStatus(models.TextChoices):
    OPEN = "Open", "Open"
    INTERESTED = "Interested", "Interested"
    NOT_INTERESTED = "Not Interested", "Not Interested"
    FOLLOW_UP = "Follow Up", "Follow Up"
    FTD = "FTD", "FTD"


class LeadActivityType(models.TextChoices):
    CALL = "CALL", "Call"
    CALL_RECEIVED = "CALL_RECEIVED", "Call Received"
    STATUS_CHANGE = "STATUS_CHANGE", "Status Change"
    ASSIGNMENT = "ASSIGNMENT", "Assignment"
    REMINDER_DUE = "REMINDER_DUE", "Reminder Due"
    NOTE = "NOTE", "Note"
    SYSTEM_EVENT = "SYSTEM_EVENT", "System Event"
    SOURCE_CHANGE = "SOURCE_CHANGE", "Source Change"
    SMS = "SMS", "SMS"



DEFAULT_ROLLOVER_MINUTES_BY_GRADE = {
    "G1_WFO": 7 * 24 * 60,  # 7 days
    "G1_WFH": 7 * 24 * 60,  # 7 days
    "G2": 7 * 24 * 60,  # 7 days
}
