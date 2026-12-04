import json
import os
import re
import subprocess
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Read-only, redacted inventory of one local DJI FlightRecord TXT file."

    def add_arguments(self, parser):
        parser.add_argument("txt_file", help="Local DJIFlightRecord TXT path.")
        parser.add_argument(
            "--parser-path",
            help="Parser executable; defaults to DJI_PARSER_PATH.",
        )

    def handle(self, *args, **options):
        source = Path(options["txt_file"]).expanduser().resolve()
        parser_path = Path(
            options["parser_path"] or settings.DJI_PARSER_PATH
        ).expanduser().resolve()
        if not source.is_file():
            raise CommandError("DJI TXT file does not exist or is not a regular file.")
        if not parser_path.is_file() or not os.access(parser_path, os.X_OK):
            raise CommandError("DJI parser executable is unavailable.")

        try:
            completed = subprocess.run(
                [str(parser_path), "--inventory", str(source)],
                shell=False,
                env=os.environ.copy(),
                capture_output=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CommandError("DJI inventory process could not complete.") from exc
        if completed.returncode != 0:
            match = re.search(rb"\[diagnostic_code=([A-Z0-9_]+)\]", completed.stderr)
            code = match.group(1).decode("ascii") if match else "DJI_INVENTORY_FAILED"
            raise CommandError(f"DJI inventory process rejected the source file ({code}).")
        try:
            inventory = json.loads(completed.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CommandError("DJI inventory process returned invalid output.") from exc

        # The Rust inventory contains only type names and aggregate counts. It
        # never emits raw values, filenames, serials, coordinates, messages, or IDs.
        self.stdout.write(json.dumps(inventory, indent=2, sort_keys=True))
