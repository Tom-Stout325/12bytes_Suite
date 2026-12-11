"""Compatibility imports for older callers of Schedule C PDF views."""
from reports.views import schedule_c_pdf_download, schedule_c_pdf_preview

__all__ = ["schedule_c_pdf_download", "schedule_c_pdf_preview"]
