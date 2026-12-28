from __future__ import annotations
from django.urls import path, include

from . import job_exports
from . import views
from .vehicle_tax_review import tax_review
from .reporting_reviews import ReportingReviewView

from .views import *

from .job_expenses import customize

app_name = "reports"

urlpatterns = [
    path("jobs/<int:pk>/", job_exports.profitability, name="job_profitability"),
    path("jobs/<int:pk>/expenses/", customize, name="job_expense_customize"),
    path("jobs/<int:pk>/pdf/", job_exports.profitability, {"download": True}, name="job_profitability_pdf"),
    path("jobs/<int:pk>/archive/", job_exports.job_archive, name="job_archive_zip"),
    path("", views.ReportsHomeView.as_view(), name="home"),
    path("schedule-c/", views.schedule_c, name="schedule_c"),
    path("schedule-c/yoy/", views.schedule_c_yoy, name="schedule_c_yoy"),
    path("schedule-c/pdf/preview/", views.schedule_c_pdf_preview, name="schedule_c_pdf_preview"),
    path("schedule-c/pdf/download/", views.schedule_c_pdf_download, name="schedule_c_pdf_download"),
    path("schedule-c/yoy/pdf/preview/", views.schedule_c_yoy_pdf_preview, name="schedule_c_yoy_pdf_preview"),
    path("schedule-c/yoy/pdf/download/", views.schedule_c_yoy_pdf_download, name="schedule_c_yoy_pdf_download"),

    # Profit & Loss (Books)
    path("profit-loss/", views.profit_loss, name="profit_loss"),
    path("profit-loss/yoy/", views.profit_loss_yoy, name="profit_loss_yoy"),
    path("profit-loss/pdf/preview/", views.profit_loss_pdf_preview, name="profit_loss_pdf_preview"),
    path("profit-loss/pdf/download/", views.profit_loss_pdf_download, name="profit_loss_pdf_download"),
    path("profit-loss/yoy/pdf/preview/", views.profit_loss_yoy_pdf_preview, name="profit_loss_yoy_pdf_preview"),
    path("profit-loss/yoy/pdf/download/", views.profit_loss_yoy_pdf_download, name="profit_loss_yoy_pdf_download"),
    path("tax-review/", tax_review, name="tax_review"),
    path("tax-review/journal/<int:pk>/", ReportingReviewView.as_view(), name="book_posting_review"),
    path("tax-review/section-179/<int:pk>/", ReportingReviewView.as_view(capital=True), name="section179_review"),
    path("tax-packet/", views.tax_packet, name="tax_packet"),
    path("tax-packet/pdf/preview/", views.tax_packet_pdf_preview, name="tax_packet_pdf_preview"),
    path("tax-packet/pdf/download/", views.tax_packet_pdf_download, name="tax_packet_pdf_download"),
    
    # Custom reports
    path("travel-expense-summary/", TravelExpenseSummaryView.as_view(), name="travel_expense_summary",),
    path("travel-expenses/pdf/", TravelExpenseSummaryPDFView.as_view(),name="travel_expense_summary_pdf",),
]
