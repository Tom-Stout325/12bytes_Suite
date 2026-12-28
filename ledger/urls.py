from .transport_review import history
from .job_lifecycle import lifecycle
from .models import Transaction
from .vehicle_tax_views import VehicleTaxDecisionView
from django.urls import path
from .views import (
    TransactionListView,
    TransactionCreateView,
    TransactionUpdateView,
    TransactionDetailView,
    TransactionDeleteView,
    RecurringExpenseListView,
    RecurringExpenseCreateView,
    RecurringExpenseUpdateView,
    RecurringExpenseDeleteView,
    process_recurring_expenses,
    ContactListView,
    ContactCreateView,
    ContactUpdateView,
    ContactDeleteView,
    SubCategoryListView,
    SubCategoryCreateView,
    SubCategoryUpdateView,
    SubCategoryDeleteView,
    TeamListView,
    TeamCreateView,
    TeamUpdateView,
    TeamDeleteView,
    JobListView,
    JobDetailView,
    JobCreateView,
    JobUpdateView,
    subcategory_requirements,
)

app_name = "ledger"

urlpatterns = [
    path("transactions/", TransactionListView.as_view(), name="transaction_list"),
    path("transactions/transport-review/", history, name="transport_history"),
    path("transactions/new/", TransactionCreateView.as_view(), name="transaction_create"),
    path("transactions/<int:pk>/", TransactionDetailView.as_view(), name="transaction_detail"),
    path("transactions/<int:pk>/edit/", TransactionUpdateView.as_view(), name="transaction_update"),
    path("transactions/<int:pk>/vehicle-tax/", VehicleTaxDecisionView.as_view(target_model=Transaction), name="transaction_vehicle_tax"),
    path("transactions/<int:pk>/delete/", TransactionDeleteView.as_view(), name="transaction_delete"),

    path("recurring-expenses/", RecurringExpenseListView.as_view(), name="recurring_expense_list"),
    path("recurring-expenses/new/", RecurringExpenseCreateView.as_view(), name="recurring_expense_create"),
    path("recurring-expenses/<int:pk>/edit/", RecurringExpenseUpdateView.as_view(), name="recurring_expense_update"),
    path("recurring-expenses/<int:pk>/delete/", RecurringExpenseDeleteView.as_view(), name="recurring_expense_delete"),
    path("recurring-expenses/process/", process_recurring_expenses, name="process_recurring_expenses"),

    path("contacts/", ContactListView.as_view(), name="contact_list"),
    path("contacts/new/", ContactCreateView.as_view(), name="contact_create"),
    path("contacts/<int:pk>/edit/", ContactUpdateView.as_view(), name="contact_update"),
    path("contacts/<int:pk>/delete/", ContactDeleteView.as_view(), name="contact_delete"),

    path("subcategories/", SubCategoryListView.as_view(), name="subcategory_list"),
    path("subcategories/new/", SubCategoryCreateView.as_view(), name="subcategory_create"),
    path("subcategories/<int:pk>/edit/", SubCategoryUpdateView.as_view(), name="subcategory_update"),
    path("subcategories/<int:pk>/delete/", SubCategoryDeleteView.as_view(), name="subcategory_delete"),

    path("subcategories/<int:pk>/vehicle-tax/", VehicleTaxDecisionView.as_view(), name="subcategory_vehicle_tax"),
    path("subcategories/<int:pk>/requirements/", subcategory_requirements, name="subcategory_requirements"),

    path("teams/", TeamListView.as_view(), name="team_list"),
    path("teams/new/", TeamCreateView.as_view(), name="team_create"),
    path("teams/<int:pk>/edit/", TeamUpdateView.as_view(), name="team_update"),
    path("teams/<int:pk>/delete/", TeamDeleteView.as_view(), name="team_delete"),
    path("jobs/", JobListView.as_view(), name="job_list"),
    path("jobs/new/", JobCreateView.as_view(), name="job_create"),
    path("jobs/<int:pk>/", JobDetailView.as_view(), name="job_detail"),
    path("jobs/<int:pk>/edit/", JobUpdateView.as_view(), name="job_update"),
    path("jobs/<int:pk>/archive/", lifecycle, {"action": "archive"}, name="job_archive"),
    path("jobs/<int:pk>/restore/", lifecycle, {"action": "restore"}, name="job_restore"),
    path("jobs/<int:pk>/delete/", lifecycle, {"action": "delete"}, name="job_delete"),

]
