from django.db import models


class VehicleTaxClass(models.TextChoices):
    UNSPECIFIED = "", "Unspecified"
    NOT_APPLICABLE = "not_applicable", "Not a vehicle tax expense"
    OPERATING = "operating", "Vehicle operating expense"
    LEASE = "lease", "Vehicle lease"
    SHORT_RENTAL = "short_rental", "Short-term business rental charge"
    PARKING_TOLLS = "parking_tolls", "Business parking and tolls"
    INTEREST = "interest", "Vehicle loan interest"
    PROPERTY_TAX = "property_tax", "Vehicle personal property tax"
    PRINCIPAL = "principal", "Loan principal"
    ACQUISITION = "acquisition", "Vehicle acquisition"
    DEPRECIATION = "depreciation", "Depreciation"
    SECTION_179 = "section_179", "Section 179"
    BONUS = "bonus", "Bonus depreciation"
    PERSONAL = "personal", "Personal or commuting"
    REIMBURSEMENT = "reimbursement", "Reimbursement"


class VehicleTaxAllocation(models.TextChoices):
    UNSPECIFIED = "", "Unresolved allocation"
    ANNUAL = "annual", "Apply annual business-use percentage"
    ALLOCATED = "allocated", "Already allocated to business use"
    PERCENT = "percent", "Documented business-use percentage"
    DIRECT = "direct", "Entire amount is a qualifying business expense"
    PERSONAL = "personal", "Personal or commuting"
