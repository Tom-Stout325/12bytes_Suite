"""Labels shared by vehicle review and job reports. Eligibility stays in tax_calculation."""

from vehicles.models import VehicleYear


STATUS = {
    "missing_schedule_c_line": ("Expense tax line missing", "Review the expense subcategory and its Schedule C line."),
    "missing_vehicle": ("Missing Vehicle association", "Select the tracked vehicle on the original transaction."),
    "missing_transport": ("Transportation type missing", "Choose how you travelled on the original transaction."),
    "unclassified_vehicle_expense": ("Unclassified vehicle expense", "Review the historical posting and confirm its expense classification."),
    "personal_vehicle_method_unknown": ("Personal vehicle deduction method not established",
        "Review the transport selection and supporting records. A personal trip has no confirmed tracked-vehicle election."),
    "stale_posting_review": ("Posting changed since review", "Compare the saved decision with the current transaction and record a new review."),
    "missing_vehicle_year": (
        "Annual record required",
        "Create the annual tax record for this vehicle and year.",
    ),
    "missing_method": ("Method not selected", "Select a deduction method and confirm the tax-year election."),
    "unconfirmed_election": ("Election not confirmed", "Confirm the tax-year election on the annual record."),
    "missing_period_rate": ("Applicable mileage rate missing", "Add a dated mileage rate covering each listed trip date."),
    "missing_mileage_rate": (
        "Mileage rate missing",
        "Enter the applicable standard mileage rate on the annual record.",
    ),
    "unresolved_business_allocation": (
        "Allocation incomplete",
        "Review business-use allocation and the annual odometer readings.",
    ),
    "invalid_annual_mileage": (
        "Annual mileage inconsistent",
        "Reconcile annual odometer readings with logged business miles.",
    ),
    "provisional_business_use": (
        "Allocation incomplete",
        "Confirm the year-end odometer for the business-use allocation.",
    ),
    "incompatible_smr_asset_section_179": (
        "Election requires review",
        "Reconcile the vehicle’s Section 179 record with its mileage election.",
    ),
    "missing_trip_distance": (
        "Trip distance missing",
        "Complete the trip’s odometer readings in the Mileage Log.",
    ),
    "no_mileage_entries": ("Business mileage missing", "Review business mileage in the Mileage Log."),
}


def configuration_reason(result):
    if not result or not result.vehicle_year_id:
        return "missing_vehicle_year"
    if result.selected_method not in VehicleYear.DeductionMethod.values:
        return "missing_method"
    if not result.method:
        return "unconfirmed_election"
    if result.method == VehicleYear.DeductionMethod.STANDARD_MILEAGE and result.mileage_rate is None and not result.rate_periods:
        return "missing_mileage_rate"
    return ""


def status_text(code):
    if code in STATUS:
        return STATUS[code]
    from reports.vehicle_tax_review import REASON_LABELS

    label = REASON_LABELS.get(code, "Pending review")
    return label, f"{label}. Review the associated tax records."
