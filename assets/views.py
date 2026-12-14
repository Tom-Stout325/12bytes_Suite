from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.db.models.deletion import ProtectedError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import CreateView, DeleteView, DetailView, ListView, TemplateView, UpdateView

from assets.financials import (
    acquisition_filter,
    acquisition_reconciliation,
    category_breakdown,
    equipment_portfolio,
    linked_transactions,
    operating_expense_breakdown,
    with_equipment_finances,
)
from assets.forms import AcquisitionSearchForm, AssetTypeForm, EquipmentAssetForm, FlightPlanSelectionForm
from assets.models import Asset, AssetType
from assets.permissions import (
    EDIT_ROLES, MANAGEMENT_ROLES, EquipmentWriteMixin, equipment_role, require_equipment_role,
)
from ledger.equipment import AssetTransactionPurpose, PURCHASE_POSTINGS, lock_equipment_business
from ledger.models import RecurringExpense


class EquipmentContextMixin:
    @property
    def moneypro(self):
        return self.request.resolver_match.namespace == "moneypro_equipment"

    def equipment_queryset(self):
        equipment = Asset.objects.filter(business=self.request.business)
        if not self.moneypro:
            equipment = equipment.filter(is_flightplan_equipment=True)
        return equipment

    def equipment_url(self, name, **kwargs):
        return reverse(f"{self.request.resolver_match.namespace}:{name}", kwargs=kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            equipment_namespace=self.request.resolver_match.namespace,
            moneypro_equipment=self.moneypro,
            can_edit_equipment=equipment_role(self.request) in EDIT_ROLES,
            can_manage_equipment=equipment_role(self.request) in MANAGEMENT_ROLES,
            **kwargs,
        )


def expense_year(request):
    current_year = timezone.localdate().year
    try:
        year = int(request.GET.get("year", current_year))
    except ValueError:
        return current_year
    return year if 1 <= year <= 9998 else current_year


class EquipmentFilterMixin(EquipmentContextMixin):
    def filtered_equipment(self):
        qs = self.equipment_queryset().select_related("asset_type")
        if self.moneypro:
            visibility = self.request.GET.get("visibility")
            if visibility in {"flightplan", "moneypro"}:
                qs = qs.filter(is_flightplan_equipment=visibility == "flightplan")
            status = self.request.GET.get("status", "active")
            if status == "disposed":
                qs = qs.filter(Asset.DISPOSED)
            elif status != "all":
                qs = qs.filter(Asset.INACTIVE if status == "inactive" else Asset.ACTIVE)
            search = self.request.GET.get("q", "").strip()
            if search:
                qs = qs.filter(
                    Q(name__icontains=search) | Q(manufacturer__icontains=search)
                    | Q(model__icontains=search) | Q(serial_number__icontains=search)
                )
        elif self.request.GET.get("show") != "all":
            qs = qs.filter(Asset.ACTIVE)
        asset_type = self.request.GET.get("type", "")
        if asset_type:
            try:
                qs = qs.filter(asset_type_id=int(asset_type))
            except ValueError:
                return qs.none()
        return qs


class AssetListView(LoginRequiredMixin, EquipmentFilterMixin, ListView):
    model = Asset
    template_name = "assets/assets/asset_list.html"
    context_object_name = "assets"

    def get_template_names(self):
        if self.moneypro:
            return ["assets/assets/moneypro_equipment_list.html"]
        return super().get_template_names()

    def get_queryset(self):
        qs = self.filtered_equipment()
        if self.moneypro:
            qs = with_equipment_finances(qs, business=self.request.business, year=expense_year(self.request))
        return qs.order_by("-purchase_date", "name", "pk")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        business = self.request.business
        ctx["type_filter"] = self.request.GET.get("type") or ""
        ctx["show_all"] = self.request.GET.get("show") == "all"
        ctx["type_choices"] = AssetType.objects.filter(business=business).order_by("sort_order", "name")
        if self.moneypro:
            year = expense_year(self.request)
            ctx.update(
                year=year,
                search=self.request.GET.get("q", "").strip(),
                visibility=self.request.GET.get("visibility", ""),
                status=self.request.GET.get("status", "active"),
                portfolio=equipment_portfolio(self.object_list),
            )
        return ctx


class ClassificationReviewView(LoginRequiredMixin, EquipmentFilterMixin, TemplateView):
    def get(self, request, *args, **kwargs):
        if not self.moneypro:
            raise Http404
        if "equipment" in request.GET:
            pk = request.GET["equipment"]
            if not pk.isascii() or not pk.isdecimal() or len(pk) > 18:
                raise Http404
            equipment = get_object_or_404(self.equipment_queryset(), pk=pk)
            filters = {"asset": equipment}
        else:
            filters = {"asset__in": self.filtered_equipment()}
        transactions = linked_transactions(request.business).filter(
            asset_transaction_purpose=AssetTransactionPurpose.UNCLASSIFIED, **filters,
        ).select_related("asset").order_by("-date", "-pk")
        page = Paginator(transactions, 25).get_page(request.GET.get("page"))
        return render(request, "assets/assets/classification_review.html", {
            "results": page, "can_edit_equipment": equipment_role(request) in EDIT_ROLES,
        })


class ChooseEquipmentView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, TemplateView):
    template_name = "assets/assets/choose_equipment.html"

    def candidates(self):
        return Asset.objects.filter(
            Asset.ACTIVE, business=self.request.business,
            is_flightplan_equipment=False,
        ).order_by("name", "pk")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["results"] = Paginator(self.candidates().select_related("asset_type"), 25).get_page(
            self.request.GET.get("page")
        )
        return ctx

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        lock_equipment_business(request.business)
        form = FlightPlanSelectionForm(request.POST, candidates=self.candidates().select_for_update())
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form), status=400)
        ids = [asset.pk for asset in form.cleaned_data["equipment"]]
        self.candidates().filter(pk__in=ids).update(is_flightplan_equipment=True, updated_at=timezone.now())
        messages.success(request, f"Equipment included in FlightPlan: {len(ids)}.")
        return redirect("moneypro_equipment:asset_list" if self.moneypro else "assets:asset_list")


class AssetDetailView(LoginRequiredMixin, EquipmentContextMixin, DetailView):
    model = Asset
    template_name = "assets/assets/asset_detail.html"
    context_object_name = "asset"

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        if not self.moneypro or request.POST.get("action") != "archive":
            return self.http_method_not_allowed(request, *args, **kwargs)
        require_equipment_role(request, MANAGEMENT_ROLES)
        lock_equipment_business(request.business)
        asset = get_object_or_404(self.equipment_queryset(), pk=kwargs["pk"])
        asset.is_active = False
        asset.save(update_fields=["is_active", "updated_at"])
        messages.success(request, "Equipment marked inactive.")
        return redirect(self.equipment_url("asset_detail", pk=asset.pk))

    def get_template_names(self):
        if self.moneypro:
            return ["assets/assets/moneypro_equipment_detail.html"]
        return super().get_template_names()

    def get_queryset(self):
        equipment = self.equipment_queryset().select_related(
            "asset_type", "aircraft_model", "drone_model", "drone_model__battery_family",
            "vehicle", "road_details", "purchase_contact",
        )
        if self.moneypro:
            return with_equipment_finances(
                equipment, business=self.request.business, year=expense_year(self.request),
            )
        return equipment

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.moneypro:
            year = expense_year(self.request)
            business = self.request.business
            tab = self.request.GET.get("tab", "overview")
            if tab not in {"overview", "expenses", "documents", "depreciation"}:
                tab = "overview"
            asset = self.object
            vehicle = getattr(asset, "vehicle", None)
            if vehicle and vehicle.business_id != business.pk:
                vehicle = None
            road = getattr(asset, "road_details", None)
            if road and road.business_id != business.pk:
                road = None
            ctx.update(tab=tab, year=year, linked_vehicle=vehicle, road_details=road)
            if vehicle and tab == "overview":
                ctx["vehicle_odometer"] = vehicle.miles_entries.filter(
                    business=business, date__year=year,
                ).aggregate(latest=Max("end"))["latest"]
            if tab == "depreciation":
                from reports.capital_tax import section179_asset_details

                ctx["section179_claim"] = section179_asset_details(business=business, asset=asset)
                if vehicle:
                    ctx["vehicle_tax_year"] = vehicle.years.filter(business=business, year=year).first()
            transactions = linked_transactions(business).filter(asset=self.object)
            selected = transactions.filter(date__year=year)
            if tab == "overview":
                ctx["operating_breakdown"] = operating_expense_breakdown(transactions, year=year)
                ctx["reconciliation"] = acquisition_reconciliation(self.object)
                ctx["acquisition_transactions"] = Paginator(
                    transactions.filter(acquisition_filter()), 10,
                ).get_page(self.request.GET.get("acquisition_page"))
            elif tab == "expenses":
                purpose = self.request.GET.get("purpose", "")
                if purpose in AssetTransactionPurpose.values:
                    selected = selected.filter(asset_transaction_purpose=purpose)
                ctx.update(
                    purpose=purpose,
                    purpose_choices=AssetTransactionPurpose.choices,
                    category_totals=category_breakdown(selected),
                    transaction_page=Paginator(
                        selected.select_related("category", "subcategory"), 25
                    ).get_page(self.request.GET.get("page")),
                    recurring_expenses=RecurringExpense.objects.filter(
                        business=business, asset=self.object,
                    ).select_related("subcategory"),
                )
            elif tab == "documents":
                ctx["receipt_page"] = Paginator(
                    transactions.exclude(Q(receipt="") | Q(receipt__isnull=True)), 25,
                ).get_page(self.request.GET.get("page"))
            return ctx
        if not self.object.drone_model_id and not self.object.aircraft_model_id:
            return ctx
        from flightlogs.models import FlightLog

        if self.object.drone_model_id:
            variant_flights = FlightLog.objects.filter(
                business=self.request.business,
                drone_model=self.object.drone_model,
            )
            ctx["catalog_model"] = self.object.drone_model
        else:
            variant_flights = FlightLog.objects.filter(
                business=self.request.business,
                aircraft_model=self.object.aircraft_model,
            )
            ctx["catalog_model"] = self.object.aircraft_model
        total = variant_flights.aggregate(total=Sum("air_time"))["total"]
        ctx["flight_summary"] = {
            "flights": variant_flights.count(),
            "hours": total.total_seconds() / 3600 if total else 0.0,
            "last_flight": variant_flights.order_by("-flight_date").values_list("flight_date", flat=True).first(),
        }
        family = self.object.drone_model.battery_family if self.object.drone_model_id else None
        if family:
            from drones.batteries import battery_family_flights
            battery_flights = battery_family_flights(
                business=self.request.business,
                drone_model=self.object.drone_model,
            )
        else:
            battery_flights = variant_flights
        batteries = {}
        for flight in battery_flights.only(
            "battery_serial_internal", "battery_serial_printed", "battery_name",
            "battery_cycle_count", "air_time", "flight_date",
        ):
            identifier = (flight.battery_serial_internal or flight.battery_serial_printed).strip()
            if not identifier:
                continue
            item = batteries.setdefault(identifier, {
                "identifier": identifier, "name": "", "cycle_count": None,
                "flights": 0, "hours": 0.0, "last_used": None,
            })
            item["flights"] += 1
            if flight.air_time:
                item["hours"] += flight.air_time.total_seconds() / 3600
            if flight.battery_cycle_count is not None:
                item["cycle_count"] = max(item["cycle_count"] or 0, flight.battery_cycle_count)
            if not item["name"] and flight.battery_name:
                item["name"] = flight.battery_name
            if item["last_used"] is None or flight.flight_date > item["last_used"]:
                item["last_used"] = flight.flight_date
        ctx["battery_summary"] = sorted(
            batteries.values(), key=lambda item: (item["last_used"], item["identifier"]), reverse=True
        )
        return ctx


class LinkEquipmentPurchaseView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, TemplateView):
    template_name = "assets/assets/link_equipment_purchase.html"

    def get_asset(self, *, lock=False):
        if not self.moneypro:
            raise Http404
        equipment = self.equipment_queryset()
        if lock:
            equipment = equipment.select_for_update()
        return get_object_or_404(equipment, pk=self.kwargs["pk"])

    def eligible_purchases(self, asset):
        from ledger.models import Transaction

        return Transaction.objects.filter(
            business=self.request.business, trans_type__in=PURCHASE_POSTINGS,
            is_refund=False, amount__gt=0,
        ).filter(
            Q(asset__isnull=True, asset_transaction_purpose="")
            | Q(asset=asset, asset_transaction_purpose=AssetTransactionPurpose.UNCLASSIFIED)
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        asset = self.get_asset()
        purchases = self.eligible_purchases(asset).select_related("category", "subcategory", "contact")
        if purchase_id := self.request.GET.get("purchase"):
            try:
                purchase_id = int(purchase_id)
            except ValueError:
                raise Http404 from None
            ctx["purchase"] = get_object_or_404(purchases, pk=purchase_id)
            ctx["purchase_revision"] = ctx["purchase"].updated_at.isoformat()
        else:
            form = AcquisitionSearchForm(self.request.GET, business=self.request.business)
            ctx["search_form"] = form
            if form.is_valid():
                ctx["purchases"] = Paginator(form.filter_purchases(purchases), 25).get_page(
                    self.request.GET.get("page")
                )
        ctx["asset"] = asset
        return ctx

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        if not self.moneypro:
            raise Http404
        lock_equipment_business(request.business)
        asset = self.get_asset()
        try:
            purchase_id = int(request.POST.get("purchase", ""))
        except ValueError:
            raise Http404 from None
        purchases = self.eligible_purchases(asset)
        purchase = get_object_or_404(purchases.select_for_update(), pk=purchase_id)
        if request.POST.get("revision") != purchase.updated_at.isoformat():
            messages.error(request, "This transaction changed. Review its current details before linking it.")
            return redirect(self.equipment_url("link_purchase", pk=asset.pk))
        asset = self.get_asset(lock=True)
        # Update just the association so historical accounting fields stay as posted.
        purchases.filter(pk=purchase.pk).update(
            asset=asset, asset_transaction_purpose=AssetTransactionPurpose.ACQUISITION,
            updated_at=timezone.now(),
        )
        messages.success(request, "Existing purchase linked to equipment.")
        return redirect(self.equipment_url("asset_detail", pk=asset.pk))


class EquipmentReceiptView(LoginRequiredMixin, EquipmentContextMixin, DetailView):
    def get(self, request, pk, transaction_pk=None):
        asset = get_object_or_404(self.equipment_queryset(), pk=pk)
        receipt = asset.receipt
        if transaction_pk is not None:
            receipt = get_object_or_404(
                linked_transactions(request.business), pk=transaction_pk, asset=asset,
            ).receipt
        if not receipt:
            raise Http404("Receipt unavailable.")
        try:
            return FileResponse(receipt.open("rb"), as_attachment=True)
        except FileNotFoundError as error:
            raise Http404("Receipt unavailable.") from error


class AssetCreateView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, CreateView):
    model = Asset
    form_class = EquipmentAssetForm
    template_name = "assets/assets/asset_form.html"

    def get_initial(self):
        initial = super().get_initial()
        initial["is_flightplan_equipment"] = not self.moneypro
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        kwargs["general_equipment"] = self.moneypro
        kwargs["can_manage"] = equipment_role(self.request) in MANAGEMENT_ROLES
        return kwargs

    @transaction.atomic
    def form_valid(self, form):
        form.instance.business = self.request.business
        resp = super().form_valid(form)
        if not self.moneypro and not self.object.is_flightplan_equipment:
            messages.success(self.request, "Equipment created and available in MoneyPro.")
        else:
            messages.success(self.request, "Equipment created.")
        return resp

    def get_success_url(self):
        if not self.moneypro and not self.object.is_flightplan_equipment:
            return self.equipment_url("asset_list")
        return self.equipment_url("asset_detail", pk=self.object.pk)


class AssetUpdateView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, UpdateView):
    model = Asset
    form_class = EquipmentAssetForm
    template_name = "assets/assets/asset_form.html"

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        lock_equipment_business(request.business)
        return super().post(request, *args, **kwargs)

    def get_queryset(self):
        return self.equipment_queryset().select_related("asset_type")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["business"] = self.request.business
        kwargs["general_equipment"] = self.moneypro
        kwargs["can_manage"] = equipment_role(self.request) in MANAGEMENT_ROLES
        return kwargs

    def form_valid(self, form):
        resp = super().form_valid(form)
        if not self.moneypro and not self.object.is_flightplan_equipment:
            messages.success(self.request, "Equipment removed from FlightPlan. It remains available in MoneyPro.")
        else:
            messages.success(self.request, "Equipment updated.")
        return resp

    def get_success_url(self):
        if not self.moneypro and not self.object.is_flightplan_equipment:
            return self.equipment_url("asset_list")
        return self.equipment_url("asset_detail", pk=self.object.pk)


class AssetDeleteView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, DeleteView):
    equipment_roles = MANAGEMENT_ROLES
    http_method_names = ["get", "post", "head", "options"]
    model = Asset
    template_name = "assets/assets/asset_confirm_delete.html"

    def get_queryset(self):
        return self.equipment_queryset()

    def form_valid(self, form):
        detail_url = self.equipment_url("asset_detail", pk=self.object.pk)
        try:
            with transaction.atomic():
                lock_equipment_business(self.request.business)
                self.object = get_object_or_404(self.get_queryset().select_for_update(), pk=self.object.pk)
                if self.object.flight_logs.exists():
                    messages.error(self.request, "This equipment has flight history. Mark it inactive to retain that history.")
                    return redirect(detail_url)
                response = super().form_valid(form)
        except ProtectedError:
            if hasattr(self.object, "vehicle"):
                messages.error(self.request, "Unlink the vehicle before deleting this equipment.")
            else:
                messages.error(self.request, "This equipment is linked to financial records. Mark it inactive to retain those links.")
            return redirect(detail_url)
        messages.success(self.request, "Equipment deleted.")
        return response

    def get_success_url(self):
        return self.equipment_url("asset_list")


class AssetTypeListView(LoginRequiredMixin, EquipmentContextMixin, ListView):
    model = AssetType
    template_name = "assets/types/asset_type_list.html"
    context_object_name = "asset_types"

    def get_queryset(self):
        return AssetType.objects.filter(business=self.request.business).order_by("sort_order", "name")


class AssetTypeCreateView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, CreateView):
    equipment_roles = MANAGEMENT_ROLES
    model = AssetType
    form_class = AssetTypeForm
    template_name = "assets/types/asset_type_form.html"

    def form_valid(self, form):
        form.instance.business = self.request.business
        resp = super().form_valid(form)
        messages.success(self.request, "Equipment type created.")
        return resp

    def get_success_url(self):
        return self.equipment_url("asset_type_list")


class AssetTypeUpdateView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, UpdateView):
    equipment_roles = MANAGEMENT_ROLES
    model = AssetType
    form_class = AssetTypeForm
    template_name = "assets/types/asset_type_form.html"

    def get_queryset(self):
        return AssetType.objects.filter(business=self.request.business)

    def form_valid(self, form):
        resp = super().form_valid(form)
        messages.success(self.request, "Equipment type updated.")
        return resp

    def get_success_url(self):
        return self.equipment_url("asset_type_list")


class AssetTypeDeleteView(LoginRequiredMixin, EquipmentWriteMixin, EquipmentContextMixin, DeleteView):
    equipment_roles = MANAGEMENT_ROLES
    model = AssetType
    template_name = "assets/types/asset_type_confirm_delete.html"

    def get_queryset(self):
        return AssetType.objects.filter(business=self.request.business)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        try:
            self.object.delete()
        except ProtectedError:
            messages.error(request, "This type is used by one or more equipment records. Mark it inactive instead.")
            return redirect(self.equipment_url("asset_type_list"))
        messages.success(self.request, "Equipment type deleted.")
        return redirect(self.get_success_url())

    def get_success_url(self):
        return self.equipment_url("asset_type_list")
