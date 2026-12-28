"""Trusted job context for the existing financial entry forms."""
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse

from assets.permissions import require_equipment_role
from ledger.models import Job


def job_parameter(request, name, *, current=False):
    if name not in request.GET:
        return None
    value = request.GET[name]
    if not value.isascii() or not value.isdigit() or len(value) > 18:
        raise Http404("Invalid job.")
    jobs = Job.objects.filter(business=request.business)
    if current:
        require_equipment_role(request)
        jobs = jobs.filter(archived_at__isnull=True)
        if request.method == "POST":
            jobs = jobs.select_for_update()
    return get_object_or_404(jobs, pk=int(value))


def job_url(job):
    return reverse("ledger:job_detail", args=[job.pk])


def bind_job(form, job):
    if job:
        form.initial["job"] = job.pk
        form.fields["job"].disabled = True
        if form.is_bound and form.data.get("job") not in (None, "", str(job.pk)):
            form.add_error("job", "The submitted job differs from the originating job.")
        form.fields["job"].help_text = "This entry will be linked to the originating job."
