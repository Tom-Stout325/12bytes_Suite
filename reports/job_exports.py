"""Job reports and streamed, all-or-nothing portable job archives."""
import csv
import logging
from itertools import chain
from io import TextIOWrapper
from pathlib import PurePosixPath
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

from django.contrib.auth.decorators import login_required
from django.db.models import Prefetch
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils.text import get_valid_filename
from django.core.exceptions import SuspiciousFileOperation
from django.views.decorators.http import require_safe

from assets.permissions import EDIT_ROLES, MANAGEMENT_ROLES, equipment_role
from invoices.models import InvoiceItem
from invoices.services import render_invoice_pdf_bytes
from ledger.models import Job
from reports.job_financials import job_figures
from reports.pdf import render_pdf_from_template

logger = logging.getLogger(__name__)


def report_context(request, pk):
    job = get_object_or_404(Job.objects.select_related("business", "client"), pk=pk, business=request.business)
    return {"job": job, "figures": job_figures(job, with_tax=True), "title": "Job Profitability Report",
            "section": "financial", "plans": list(job.ops_plans.filter(business=request.business)),
            "requests": list(job.special_requests.filter(business=request.business))}


def pdf(request, context, filename):
    return render_pdf_from_template(request=request, template_name="reports/jobs/paper.html",
                                    context=context, filename=filename, download=True).response


@login_required
@require_safe
def profitability(request, pk, download=False):
    context = report_context(request, pk)
    if download:
        return pdf(request, context, f"Job-Profitability-{pk}.pdf")
    if request.GET.get("print") == "1":
        return render(request, "reports/jobs/paper.html", {**context, "print_report": True})
    role = equipment_role(request)
    return render(request, "reports/jobs/report.html", {**context, "interactive": True,
                  "can_customize": role in EDIT_ROLES, "can_manage_tax": role in MANAGEMENT_ROLES})


def safe_name(value, fallback):
    basename = PurePosixPath(str(value).replace(chr(92), "/")).name
    try:
        return get_valid_filename(basename).lstrip(".")[:155] or fallback
    except SuspiciousFileOperation:
        return fallback


def unique_name(folder, name, used):
    path = PurePosixPath(name)
    target = f"{folder}/{name}"
    suffix = 1
    while target.casefold() in used:
        suffix += 1
        target = f"{folder}/{path.stem}-{suffix}{path.suffix}"
    used.add(target.casefold())
    return target


class MissingAttachment(Exception):
    pass


def include_file(archive, target, field, description):
    try:
        with field.storage.open(field.name, "rb") as source, archive.open(target, "w", force_zip64=True) as dest:
            copyfileobj(source, dest, 128 * 1024)
    except Exception as exc:
        raise MissingAttachment(description) from exc


def csv_summary(archive, path, columns, queryset):
    rows = iter(queryset.iterator(chunk_size=500))
    first = next(rows, None)
    if first is None:
        return
    with archive.open(path, "w", force_zip64=True) as raw, TextIOWrapper(raw, encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(columns)
        for row in chain([first], rows):
            writer.writerow(["'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v for v in row])


def write_archive(request, archive, context):
    job = context["job"]
    sections = [("summary", "Job Summary"), ("financial", "Job Profitability Report")]
    if job.is_drone_job:
        sections.append(("operations", "Drone Operations"))
    if context["requests"]:
        sections.append(("requests", "Special Requests"))
    for section, title in sections:
        filename = title + ".pdf"
        archive.writestr(filename, pdf(request, {**context, "section": section, "title": title}, filename).content)

    used = set()
    for doc in job.documents.filter(business=request.business).iterator():
        name = safe_name(doc.original_filename, f"document-{doc.pk}")
        include_file(archive, unique_name("Documents", name, used), doc.file, f"document {doc.pk} ({name})")

    for inv in job.invoices.filter(business=request.business, contact__business=request.business).select_related(
            "business", "contact", "job").prefetch_related(
                Prefetch("items", queryset=InvoiceItem.objects.filter(business=request.business))
            ).iterator(chunk_size=50):
        name = safe_name(inv.invoice_number, f"invoice-{inv.pk}") + ".pdf"
        target = unique_name("Invoices", name, used)
        if inv.pdf_file:
            include_file(archive, target, inv.pdf_file, f"invoice {inv.invoice_number}")
        else:
            archive.writestr(target, render_invoice_pdf_bytes(invoice=inv, persist_totals=False))

    csv_summary(archive, "Transactions/Transactions.csv",
                ["Date", "Type", "Description", "Category", "Amount", "Refund", "Invoice number"],
                job.transactions.filter(business=request.business, category__business=request.business).order_by("date", "pk")
                .values_list("date", "trans_type", "description", "category__name", "amount", "is_refund", "invoice_number"))
    csv_summary(archive, "Mileage/Mileage.csv", ["Date", "Vehicle", "Type", "Begin", "End", "Miles", "Notes"],
                job.mileage_entries.filter(business=request.business, vehicle__business=request.business).order_by("date", "pk")
                .values_list("date", "vehicle__label", "mileage_type", "begin", "end", "total", "notes"))


@login_required
@require_safe
def job_archive(request, pk):
    context = report_context(request, pk)
    job = context["job"]
    file = TemporaryFile("w+b")
    try:
        with ZipFile(file, "w", compression=ZIP_DEFLATED) as archive:
            write_archive(request, archive, context)
        file.seek(0)
        return FileResponse(file, as_attachment=True, content_type="application/zip",
                            filename=f"{safe_name(job.job_number, str(pk))}_{safe_name(job.label, 'Job')}.zip")
    except MissingAttachment as exc:
        file.close()
        return HttpResponse(f"Archive unavailable. Could not retrieve {exc}. Check the attachment and retry.",
                            status=409, content_type="text/plain")
    except Exception:
        file.close()
        logger.exception("Could not export job %s", pk)
        return HttpResponse("Archive unavailable. A report or attachment could not be generated.",
                            status=503, content_type="text/plain")
