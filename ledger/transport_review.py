"""Explicit selection, read-only projection and atomic application of historical corrections."""

from collections import defaultdict
from copy import copy
from decimal import Decimal
import hashlib
import json

from django import forms
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import OperationalError, connection, transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from assets.permissions import MANAGEMENT_ROLES, require_equipment_role
from reports.schedule_c import ordinary_expense_deduction
from ledger.equipment import lock_equipment_business
from ledger.models import Category, Job, SubCategory, Transaction, VehicleTaxClassification
from ledger.vehicle_tax_choices import VehicleTaxAllocation as Allocation, VehicleTaxClass as TaxClass
from vehicles.models import Vehicle, VehicleYear
from vehicles.tax_calculation import calculate_vehicle_tax, with_effective_decisions
from vehicles.tax_status import status_text

SALT = "ledger.transport-review.v1"
ALL = [("", "All")]


class Filters(forms.Form):
    year = forms.IntegerField(required=False, min_value=1900, max_value=9999)
    start = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    category = forms.ModelChoiceField(queryset=Category.objects.none(), required=False)
    subcategory = forms.ModelChoiceField(queryset=SubCategory.objects.none(), required=False)
    transport = forms.ChoiceField(choices=ALL + list(Transaction.TRANSPORT_CHOICES), required=False)
    vehicle = forms.ModelChoiceField(queryset=Vehicle.objects.none(), required=False)
    job = forms.ModelChoiceField(queryset=Job.objects.none(), required=False)
    status = forms.ChoiceField(
        choices=[
            ("unresolved", "Needs review"),
            ("reviewed", "Posting reviewed"),
            ("default", "Effective default"),
            ("all", "All statuses"),
        ],
        required=False,
    )
    allocation = forms.ChoiceField(
        choices=[("", "All allocations"), ("missing", "Unresolved allocation"), *Allocation.choices[1:]],
        required=False,
    )

    def __init__(self, data, business):
        super().__init__(data, auto_id="filter_%s")
        self.fields["category"].queryset = Category.objects.filter(business=business, category_type="expense")
        self.fields["subcategory"].queryset = SubCategory.objects.filter(
            business=business, category__business=business, category__category_type="expense"
        )
        self.fields["vehicle"].queryset = Vehicle.objects.filter(business=business)
        self.fields["job"].queryset = Job.objects.filter(business=business)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] < data["start"]:
            self.add_error("end", "End date must be on or after the start date.")
        return data


class Proposal(forms.Form):
    operation = forms.ChoiceField(
        choices=[("classify", "Review tax classification"), ("assign", "Assign tracked vehicle")]
    )
    classification = forms.ChoiceField(choices=TaxClass.choices, required=False)
    allocation = forms.ChoiceField(choices=Allocation.choices, required=False)
    business_percent = forms.DecimalField(required=False, min_value=0, max_value=100, decimal_places=2)
    vehicle = forms.ModelChoiceField(
        queryset=Vehicle.objects.none(), required=False, label="Proposed tracked vehicle"
    )
    include_rentals = forms.BooleanField(
        required=False, label="I verified that selected rental entries were recorded with the wrong transport"
    )
    reason = forms.CharField(max_length=300, strip=True)

    def __init__(self, data=None, *, business):
        super().__init__(data)
        self.fields["vehicle"].queryset = Vehicle.objects.filter(business=business, is_active=True)
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs["class"] = (
                    "form-select" if isinstance(field.widget, forms.Select) else "form-control"
                )

    def clean(self):
        data = super().clean()
        if data.get("operation") == "assign":
            if not data.get("vehicle"):
                self.add_error("vehicle", "Choose an active tracked vehicle.")
        elif data.get("operation") == "classify":
            if not data.get("classification"):
                self.add_error("classification", "Choose a classification.")
            if not data.get("allocation") and data.get("classification") in {
                TaxClass.OPERATING,
                TaxClass.LEASE,
                TaxClass.SHORT_RENTAL,
                TaxClass.INTEREST,
                TaxClass.PROPERTY_TAX,
                TaxClass.PARKING_TOLLS,
            }:
                self.add_error("allocation", "Choose the documented allocation for these expenses.")
            if data.get("allocation") == Allocation.PERCENT and data.get("business_percent") is None:
                self.add_error("business_percent", "Enter a documented percentage.")
            if data.get("allocation") != Allocation.PERCENT and data.get("business_percent") is not None:
                self.add_error("business_percent", "Choose percentage allocation to enter a percentage.")
        return data


def candidates(business):
    queryset = Transaction.objects.filter(
        business=business,
        trans_type="expense",
        category__business=business,
        category__category_type="expense",
        subcategory__business=business,
    )
    return (
        with_effective_decisions(queryset, business)
        .filter(
            Q(subcategory__requires_transport=True)
            | Q(subcategory__requires_vehicle=True)
            | ~Q(transport_type="")
            | Q(vehicle__isnull=False)
            | Q(asset__vehicle__isnull=False)
            | Q(default_id__isnull=False)
            | Q(reviewed_id__isnull=False)
            | Q(subcategory__schedule_c_line="car_truck")
            | Q(subcategory__schedule_c_line="", category__schedule_c_line="car_truck")
        )
        .filter(
            Q(vehicle__isnull=True) | Q(vehicle__business=business),
            Q(job__isnull=True) | Q(job__business=business),
            Q(asset__isnull=True) | Q(asset__business=business),
            Q(asset__vehicle__isnull=True) | Q(asset__vehicle__business=business),
        )
        .select_related("vehicle", "asset__vehicle", "job", "subcategory__category", "category")
    )


def outcomes(business, rows, proposals=None):
    treatments = {}
    for year in sorted({tx.date.year for tx in rows}):
        for vehicle in calculate_vehicle_tax(business=business, year=year, proposals=proposals):
            by_posting = defaultdict(list)
            for issue in vehicle.review:
                by_posting[issue.posting_id].append(issue.code)
            for p in vehicle.postings:
                issues = by_posting[p.posting_id]
                if not vehicle.method and vehicle.vehicle_id and "missing_or_unconfirmed_election" in issues:
                    issues.append(
                        "missing_vehicle_year" if not vehicle.vehicle_year_id else "unconfirmed_election"
                    )
                allowed = p.allowable_amount
                if p.classification == TaxClass.INTEREST and vehicle.interest_source not in (
                    "ledger",
                    "ledger_reconciled",
                ):
                    allowed = None
                    if "interest_reconciliation_incomplete" not in issues:
                        issues.append("interest_reconciliation_incomplete")
                treatments[p.posting_id] = (p, allowed, issues)
    for tx in rows:
        if tx.pk not in treatments:
            allowed = ordinary_expense_deduction(tx)
            treatments[tx.pk] = (None, allowed, [] if allowed is not None else ["missing_schedule_c_line"])
    return treatments


def current_rows(business, entries):
    decisions = VehicleTaxClassification.objects.filter(
        business=business, pk__in={pk for tx in entries for pk in (tx.reviewed_id, tx.default_id) if pk}
    ).in_bulk()
    treatments = outcomes(business, entries)
    rows = []
    for tx in entries:
        decision = decisions.get(tx.reviewed_id or tx.default_id)
        posting, allowed, issues = treatments.get(tx.pk, (None, None, []))
        classification = decision.classification if decision else ""
        allocation = decision.allocation if decision else ""
        rows.append(
            {
                "tx": tx,
                "class": classification,
                "allocation": allocation,
                "class_label": TaxClass(classification).label,
                "allocation_label": Allocation(allocation).label,
                "percent": decision.business_percent if decision else None,
                "status": "Needs review"
                if issues
                else (
                    "Posting reviewed"
                    if tx.reviewed_id
                    else "Effective default"
                    if tx.default_id
                    else "Ordinary travel"
                ),
                "issues": issues,
                "allowed": allowed,
                "covered": bool(posting and posting.covered_by_mileage),
            }
        )
    return rows


def filtered_rows(business, data):
    query = candidates(business)
    for name, lookup in (
        ("year", "date__year"),
        ("start", "date__gte"),
        ("end", "date__lte"),
        ("category", "category"),
        ("subcategory", "subcategory"),
        ("transport", "transport_type"),
        ("vehicle", "vehicle"),
        ("job", "job"),
    ):
        if data.get(name):
            query = query.filter(**{lookup: data[name]})
    rows = current_rows(business, list(query.order_by("-date", "-pk")))
    status = data.get("status") or "unresolved"
    allocation = data.get("allocation")
    return [
        row
        for row in rows
        if (
            status == "all"
            or status == "unresolved"
            and row["issues"]
            or status == "reviewed"
            and row["tx"].reviewed_id
            or status == "default"
            and row["tx"].default_id
            and not row["tx"].reviewed_id
        )
        and (not allocation or row["allocation"] == ("" if allocation == "missing" else allocation))
    ]


def build_preview(business, ids, data, *, lock=False):
    if lock:
        list(
            Transaction.objects.select_for_update()
            .filter(business=business, pk__in=ids)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
    entries = list(candidates(business).filter(pk__in=ids).order_by("pk"))
    if len(entries) != len(ids):
        raise ValidationError("The selection includes an inaccessible or ineligible transaction.")
    rows = current_rows(business, entries)
    assigning = data["operation"] == "assign"
    vehicle = data.get("vehicle") if assigning else None
    locked = set(
        VehicleYear.objects.filter(
            business=business, is_locked=True, year__in={tx.date.year for tx in entries}
        ).values_list("vehicle_id", "year")
    )
    proposals = {}
    for row in rows:
        tx = row["tx"]
        protected_ids = {
            tx.vehicle_id,
            getattr(getattr(tx.asset, "vehicle", None), "pk", None),
            getattr(vehicle, "pk", None),
        }
        reason = ""
        if any((v, tx.date.year) in locked for v in protected_ids):
            reason = "Vehicle tax year is locked."
        elif tx.reviewed_id or row["class"]:
            reason = "Existing reviewed or confirmed classification is protected. Use individual review."
        elif tx.is_refund:
            reason = "Review this refund individually with its original posting."
        elif assigning:
            if not tx.subcategory.requires_transport or (
                tx.transport_type == "rental_car" and not data["include_rentals"]
            ):
                reason = "Transport is ineligible or a rental reassignment was not explicitly authorized."
            elif tx.vehicle_id == vehicle.pk and tx.transport_type == "business_vehicle":
                reason = "This assignment is already present."
            elif tx.asset_id and getattr(tx.asset, "vehicle", None) != vehicle:
                reason = "Resolve the equipment association individually."
            else:
                copy_tx = copy(tx)
                copy_tx.vehicle = vehicle
                copy_tx.transport_type = "business_vehicle"
                try:
                    copy_tx.full_clean()
                except ValidationError as exc:
                    reason = " ".join(exc.messages)
        elif data["classification"] == TaxClass.NOT_APPLICABLE and tx.transport_type in (
            "business_vehicle",
            "personal_vehicle",
        ):
            reason = "Review conversion to ordinary travel individually."
        row["excluded"] = reason
        if not reason:
            proposals[tx.pk] = (
                {"vehicle": vehicle}
                if assigning
                else {k: data[k] for k in ("classification", "allocation", "business_percent")}
            )
    after = outcomes(business, entries, proposals) if proposals else {}
    stamps = []
    for row in rows:
        tx = row["tx"]
        projected, new_allowed, issues = after.get(tx.pk, (None, None, []))
        if not assigning and tx.pk in proposals and issues:
            # An annual configuration problem can remain after a valid posting classification.
            blocking = set(issues) - {
                "missing_vehicle_year",
                "unconfirmed_election",
                "missing_or_unconfirmed_election",
                "unresolved_business_allocation",
            }
            if blocking:
                row["excluded"] = " ".join(status_text(code)[0] for code in sorted(blocking))
        row["new_allowed"] = new_allowed
        row["new_issues"] = [status_text(code)[0] for code in issues]
        row["new_covered"] = bool(projected and projected.covered_by_mileage)
        row["new_class"] = row["class_label"] if assigning else TaxClass(data["classification"]).label
        row["new_allocation"] = row["allocation_label"] if assigning else Allocation(data["allocation"]).label
        row["new_vehicle"] = vehicle if assigning else tx.vehicle
        stamps.append(
            [
                tx.pk,
                tx.updated_at,
                VehicleTaxClassification.context_for(tx),
                tx.job_id,
                tx.invoice_number,
                tx.description,
                tx.receipt.name,
                tx.reviewed_id,
                tx.default_id,
                row["allowed"],
                row["covered"],
                row["issues"],
                row["excluded"],
                new_allowed,
                row["new_covered"],
                issues,
            ]
        )
    snapshot = hashlib.sha256(json.dumps(stamps, sort_keys=True, default=str).encode()).hexdigest()
    return rows, snapshot


def apply_rows(request, rows, data):
    for row in rows:
        if row["excluded"]:
            continue
        tx = row["tx"]
        previous = {
            "transport": tx.transport_type,
            "vehicle": tx.vehicle_id,
            "classification": row["class"],
            "allocation": row["allocation"],
            "percent": str(row["percent"]),
        }
        if data["operation"] == "assign":
            tx.transport_type = "business_vehicle"
            tx.vehicle = data["vehicle"]
            tx.save(update_fields=["transport_type", "vehicle", "updated_at"])
        else:
            VehicleTaxClassification.objects.create(
                business=request.business,
                posting=tx,
                actor=request.user,
                classification=data["classification"],
                allocation=data["allocation"],
                business_percent=data["business_percent"],
                reason=data["reason"],
            )
        new = {**previous, "transport": tx.transport_type, "vehicle": tx.vehicle_id}
        if data["operation"] == "classify":
            new.update(
                classification=data["classification"],
                allocation=data["allocation"],
                percent=str(data["business_percent"]),
            )
        LogEntry.objects.log_actions(
            user_id=request.user.pk,
            queryset=[tx],
            action_flag=CHANGE,
            change_message=json.dumps(
                {"action": data["operation"], "before": previous, "after": new, "reason": data["reason"]}
            ),
        )


@login_required
@require_http_methods(["GET", "POST"])
def history(request):
    require_equipment_role(request, MANAGEMENT_ROLES)
    filters = Filters(request.GET or {"year": timezone.localdate().year, "status": "unresolved"}, request.business)
    form = Proposal(business=request.business)
    if request.method == "POST":
        applying = request.POST.get("step") == "apply"
        try:
            if applying:
                ticket = signing.loads(request.POST.get("ticket", ""), salt=SALT, max_age=900)
                if ticket["business"] != request.business.pk or ticket["user"] != request.user.pk:
                    raise signing.BadSignature
                ids, values = ticket["ids"], ticket["values"]
            else:
                selected = request.POST.getlist("selected")
                if (
                    not selected
                    or len(selected) > 200
                    or any(not s.isascii() or not s.isdigit() or len(s) > 18 for s in selected)
                ):
                    raise ValidationError("Select between one and 200 eligible transactions.")
                ids = sorted({int(pk) for pk in selected})
                values = {field: request.POST.get(field, "") for field in form.fields}
            form = Proposal(values, business=request.business)
            with transaction.atomic():
                if applying:
                    lock_equipment_business(request.business)
                if form.is_valid():
                    rows, snapshot = build_preview(request.business, ids, form.cleaned_data, lock=applying)
                    eligible = [row for row in rows if not row["excluded"]]
                    if applying:
                        if ticket["snapshot"] != snapshot or not eligible:
                            return HttpResponseBadRequest(
                                "The preview changed or was already applied. Preview the selection again.",
                                status=409,
                            )
                        apply_rows(request, rows, form.cleaned_data)
                        messages.success(request, f"Updated {len(eligible)} selected transactions.")
                        return redirect("ledger:transport_history")
                    ticket = signing.dumps(
                        {
                            "user": request.user.pk,
                            "business": request.business.pk,
                            "ids": ids,
                            "values": values,
                            "snapshot": snapshot,
                        },
                        salt=SALT,
                        compress=True,
                    )
                    return render(
                        request,
                        "ledger/transport_preview.html",
                        {
                            "rows": rows,
                            "ticket": ticket,
                            "eligible": len(eligible),
                            "selected_total": sum((r["tx"].effective_amount for r in rows), Decimal("0")),
                            "eligible_total": sum((r["tx"].effective_amount for r in eligible), Decimal("0")),
                            "assigning": form.cleaned_data["operation"] == "assign",
                            "reason": form.cleaned_data["reason"],
                            "percent": form.cleaned_data["business_percent"],
                        },
                    )
                if applying:
                    return HttpResponseBadRequest(
                        "The proposal is no longer valid. Preview the selection again.", status=409
                    )
        except OperationalError as exc:
            if connection.vendor == "sqlite" and "locked" in str(exc).lower():
                return HttpResponseBadRequest(
                    "Another update is in progress. Preview the selection again.", status=409
                )
            raise
        except signing.BadSignature:
            return HttpResponseBadRequest("Invalid or expired preview.")
        except ValidationError as exc:
            return HttpResponseBadRequest(" ".join(exc.messages))
    rows = filtered_rows(request.business, filters.cleaned_data) if filters.is_valid() else []
    return render(
        request,
        "ledger/transport_history.html",
        {
            "filters": filters,
            "proposal": form,
            "page": Paginator(rows, 25).get_page(request.GET.get("page")),
            "selected": request.POST.getlist("selected"),
        },
    )
