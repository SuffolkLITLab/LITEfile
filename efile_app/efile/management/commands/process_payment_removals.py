"""Drain confirmed removals independently of browsers and filing-code refreshes."""

import logging
from contextlib import contextmanager
from threading import Event, Thread

from django.core.management.base import BaseCommand
from django.db import connections

from efile.services.payment_operations import process_payment_removals
from efile.utils.worker_signals import stop_on_sigterm

logger = logging.getLogger(__name__)


def run_worker(stopped):
    while not stopped.is_set():
        try:
            process_payment_removals()
        except Exception:
            logger.exception("Payment removal worker will retry")
        finally:
            connections.close_all()
        stopped.wait(5)


@contextmanager
def payment_removal_worker():
    # Share the existing always-on Machine, but run independently of code syncs.
    stopped = Event()
    thread = Thread(target=run_worker, args=(stopped,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join(timeout=35)


class Command(BaseCommand):
    help = "Process confirmed payment account removals"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        stop_on_sigterm()
        if options["once"]:
            process_payment_removals()
        else:
            run_worker(Event())
