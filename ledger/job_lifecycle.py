"""Job lifecycle decisions use a locked, tenant-scoped row and fresh dependencies."""
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from assets.permissions import require_equipment_role
from ledger.models import Job


def dependencies(job):
    relations = (("Invoices", "invoices"), ("Transactions", "transactions"), ("Mileage records", "mileage_entries"),
                 ("Documents", "documents"), ("Operations plans", "ops_plans"), ("Recurring expenses", "recurring_expenses"))
    return {label: count for label, relation in relations
            if (count := getattr(job, relation).filter(business_id=job.business_id).count())}


def confirmation(request, job, action, counts=None, *, status=200):
    counts = dependencies(job) if counts is None and action == "delete" else counts or {}
    target = "archive" if action == "delete" and counts else action
    stamp = [request.user.pk, job.business_id, job.pk, target, str(job.archived_at), str(job.updated_at)]
    context = {"job": job, "action": action, "target": target, "counts": counts,
               "final": action != "delete" or request.GET.get("step") == "confirm",
               "proof": signing.dumps(stamp, salt="jobs.lifecycle")}
    return render(request, "ledger/jobs/job_confirm_delete.html", context, status=status)


@login_required
@require_http_methods(["GET", "POST"])
def lifecycle(request, pk, action):
    require_equipment_role(request)
    jobs = Job.objects.filter(business=request.business)
    if request.method == "GET":
        return confirmation(request, get_object_or_404(jobs, pk=pk), action)
    with transaction.atomic():
        job = get_object_or_404(jobs.select_for_update(), pk=pk)
        counts = dependencies(job) if action == "delete" else {}
        if counts:
            return confirmation(request, job, "delete", counts, status=409)
        try:
            stamp = signing.loads(request.POST.get("proof", ""), salt="jobs.lifecycle", max_age=3600)
        except signing.BadSignature:
            return HttpResponseBadRequest("Reopen the confirmation for this job.")
        if stamp != [request.user.pk, job.business_id, job.pk, action, str(job.archived_at), str(job.updated_at)]:
            return HttpResponseBadRequest("The job changed. Reopen the confirmation.")
        if action == "delete":
            try:
                with transaction.atomic():
                    job.delete()
            except (ProtectedError, IntegrityError):
                counts = dependencies(job)
                if counts:
                    return confirmation(request, job, "delete", counts, status=409)
                return HttpResponseBadRequest("A protected association prevents deletion. Archive the job from Job Detail.")
            messages.success(request, "Job permanently deleted.")
        elif action == "archive" and job.archived_at is None:
            now = timezone.now()
            jobs.filter(pk=pk).update(archived_at=now, archived_by=request.user, updated_at=now)
            LogEntry.objects.log_actions(user_id=request.user.pk, queryset=[job], action_flag=CHANGE, change_message="Archived job.")
            messages.success(request, "Job archived. All associated records have been preserved.")
        elif action == "restore" and job.archived_at is not None:
            jobs.filter(pk=pk).update(archived_at=None, archived_by=None, updated_at=timezone.now())
            LogEntry.objects.log_actions(user_id=request.user.pk, queryset=[job], action_flag=CHANGE, change_message="Restored job.")
            messages.success(request, "Job restored.")
    return redirect(reverse("ledger:job_list", query={"archive": "archived"}) if action == "archive" else "ledger:job_list")
